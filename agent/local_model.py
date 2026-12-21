"""Local HuggingFace model backend for tool calling (BFCL eval + training demos).

Implements the same ``chat`` contract as ``agent.llm_client.LLMClient`` so the
official BFCL harness (``bench/bfcl_eval.py``) can evaluate local base models
and LoRA adapters without an API. Heavy imports (torch / transformers / peft)
are lazy so offline unit tests can import this module without a GPU stack.
"""
from __future__ import annotations

import ast
import json
import re
import time
from typing import Any

TOOL_CALL_RE = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.S)
FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.S)


def _loads_loose(raw: str) -> Any:
    """Parse JSON, tolerating code fences and Python-literal dicts."""
    text = FENCE_RE.sub("", raw.strip())
    try:
        return json.loads(text)
    except Exception:  # noqa: BLE001
        pass
    try:
        return ast.literal_eval(text)
    except Exception:  # noqa: BLE001
        return None


def _normalize_call(obj: Any) -> dict[str, Any] | None:
    if not isinstance(obj, dict):
        return None
    fn = obj.get("function") if isinstance(obj.get("function"), dict) else obj
    name = fn.get("name") or obj.get("name") or ""
    args = fn.get("arguments", fn.get("parameters", obj.get("arguments", obj.get("parameters", {}))))
    if isinstance(args, str):
        parsed = _loads_loose(args)
        args = parsed if parsed is not None else {"__raw__": args}
    if not isinstance(args, dict):
        args = {"__raw__": args}
    if not name:
        return None
    return {"name": str(name), "args": args}


def parse_tool_calls(text: str) -> list[dict[str, Any]]:
    """Extract tool calls from Qwen2.5-style ``<tool_call>`` blocks or bare JSON."""
    calls: list[dict[str, Any]] = []
    blocks = TOOL_CALL_RE.findall(text or "")
    if blocks:
        for raw in blocks:
            if "<function=" in raw:
                xml_calls = parse_xml_tool_calls(raw)
                if xml_calls:
                    calls.extend(xml_calls)
                continue
            obj = _loads_loose(raw)
            if isinstance(obj, list):
                for item in obj:
                    call = _normalize_call(item)
                    if call:
                        calls.append(call)
            else:
                call = _normalize_call(obj)
                if call:
                    calls.append(call)
        return calls
    # Fallback: the whole answer is a JSON object / list (common after SFT).
    stripped = (text or "").strip()
    if stripped.startswith(("{", "[")):
        obj = _loads_loose(stripped)
        items = obj if isinstance(obj, list) else [obj]
        for item in items:
            call = _normalize_call(item)
            if call:
                calls.append(call)
    return calls


XML_FUNC_RE = re.compile(r"<function=([^>\s]+)>(.*?)</function>", re.S)
XML_PARAM_RE = re.compile(r"<parameter=([^>\s]+)>(.*?)</parameter>", re.S)


def parse_xml_tool_calls(block: str) -> list[dict[str, Any]]:
    """Parse Qwen3.5-style ``<function=name><parameter=k>v</parameter></function>`` blocks."""
    calls: list[dict[str, Any]] = []
    for name, body in XML_FUNC_RE.findall(block or ""):
        args: dict[str, Any] = {}
        for key, raw in XML_PARAM_RE.findall(body):
            text = raw.strip()
            parsed = _loads_loose(text) if text[:1] in ("{", "[", '"', "'", "-") or text[:1].isdigit() or text in ("true", "false", "null") else None
            args[key.strip()] = parsed if parsed is not None else text
        calls.append({"name": name.strip(), "args": args})
    return calls


def render_prompt(tokenizer, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> str:
    kwargs: dict[str, Any] = {"tokenize": False, "add_generation_prompt": True}
    if tools:
        kwargs["tools"] = tools
    try:
        return tokenizer.apply_chat_template(messages, enable_thinking=False, **kwargs)
    except Exception:  # noqa: BLE001
        return tokenizer.apply_chat_template(messages, **kwargs)


class LocalModel:
    """A transformers causal LM with optional PEFT adapter, exposing ``chat``."""

    def __init__(
        self,
        model_path: str,
        adapter_path: str | None = None,
        device: str = "cuda",
        max_new_tokens: int = 256,
        batch_size: int = 8,
        max_prompt_tokens: int = 3584,
        model_name: str | None = None,
        merge_adapter: bool = True,
    ):
        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer

        self.torch = torch
        self.model_path = model_path
        self.adapter_path = adapter_path
        self.device = device
        self.max_new_tokens = max_new_tokens
        self.batch_size = batch_size
        self.max_prompt_tokens = max_prompt_tokens
        self.model_name = model_name or (adapter_path or model_path).rstrip("/\\").split("/")[-1].split("\\")[-1]

        self.tokenizer = AutoTokenizer.from_pretrained(model_path, trust_remote_code=True)
        if self.tokenizer.pad_token is None:
            self.tokenizer.pad_token = self.tokenizer.eos_token
        self.tokenizer.padding_side = "left"

        try:
            self.model = AutoModelForCausalLM.from_pretrained(
                model_path, dtype=torch.bfloat16, device_map=device, trust_remote_code=True,
            )
        except TypeError:
            self.model = AutoModelForCausalLM.from_pretrained(
                model_path, torch_dtype=torch.bfloat16, device_map=device, trust_remote_code=True,
            )
        if adapter_path:
            from peft import PeftModel

            # 支持逗号分隔的多个适配器（例如 SFT 适配器 + GRPO 适配器），按顺序合并
            for single in [p.strip() for p in str(adapter_path).split(",") if p.strip()]:
                self.model = PeftModel.from_pretrained(self.model, single)
                if merge_adapter:
                    self.model = self.model.merge_and_unload()
        self.model.eval()

    def generate_batch(
        self,
        prompts: list[str],
        max_new_tokens: int | None = None,
        temperature: float = 0.0,
        top_p: float | None = None,
    ) -> dict[str, Any]:
        tok = self.tokenizer
        max_new = int(max_new_tokens or self.max_new_tokens)
        enc = tok(
            prompts, return_tensors="pt", padding=True, truncation=True,
            max_length=self.max_prompt_tokens, add_special_tokens=False,
        )
        enc = {k: v.to(self.model.device) for k, v in enc.items()}
        prompt_len = int(enc["input_ids"].shape[1])
        gen_kwargs: dict[str, Any] = {
            "max_new_tokens": max_new,
            "pad_token_id": tok.pad_token_id,
            "eos_token_id": tok.eos_token_id,
        }
        if temperature and temperature > 0:
            gen_kwargs.update({"do_sample": True, "temperature": temperature, "top_p": top_p or 0.95})
        else:
            gen_kwargs.update({"do_sample": False})
        started = time.perf_counter()
        with self.torch.no_grad():
            out = self.model.generate(**enc, **gen_kwargs)
        elapsed_ms = (time.perf_counter() - started) * 1000
        gen = out[:, prompt_len:]
        texts = tok.batch_decode(gen, skip_special_tokens=True)
        prompt_tokens = [int(x) for x in enc["attention_mask"].sum(dim=1).tolist()]
        completion_tokens = [int(x) for x in (gen != tok.pad_token_id).sum(dim=1).tolist()]
        return {
            "texts": [t.strip() for t in texts],
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "elapsed_ms": elapsed_ms,
        }

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = 256,
        response_format: dict[str, Any] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        prompt = render_prompt(self.tokenizer, messages, tools)
        res = self.generate_batch([prompt], max_new_tokens=max_tokens, temperature=temperature)
        text = res["texts"][0]
        calls = parse_tool_calls(text)
        content = TOOL_CALL_RE.sub("", text).strip()
        pt, ct = res["prompt_tokens"][0], res["completion_tokens"][0]
        return {
            "content": content,
            "tool_calls": [
                {"id": f"call_{i}", "name": c["name"], "arguments": json.dumps(c["args"], ensure_ascii=False)}
                for i, c in enumerate(calls)
            ],
            "finish_reason": "tool_calls" if calls else "stop",
            "usage": {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct},
            "model": self.model_name,
            "message": {},
        }
