# BFCL v4 evaluation data

This directory contains official question and `possible_answer` JSONL files from the
[Berkeley Function Calling Leaderboard (BFCL) v4](https://github.com/ShishirPatil/gorilla/tree/main/berkeley-function-call-leaderboard),
used by `bench/bfcl_eval.py`.

- `BFCL_v4_simple_python.json` (questions) and `possible_answer/BFCL_v4_simple_python.json`
- `BFCL_v4_multiple.json` and `possible_answer/BFCL_v4_multiple.json`
- `BFCL_v4_parallel.json` and `possible_answer/BFCL_v4_parallel.json`
- `BFCL_v4_irrelevance.json` (no answer file: irrelevance expects no function call)
- `BFCL_v4_simple_javascript.json` / `possible_answer/BFCL_v4_simple_javascript.json` (kept for reference)

Data ownership and license follow the upstream Gorilla/BFCL repository.
