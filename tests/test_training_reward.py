from training.nl2mql.reward import RewardOut, reward


class FakeSemantic:
    def compile(self, q):
        return "SELECT 1"

    def execute_sync(self, sql, limit=1000):
        return [{"v": 1}]


def test_reward_success_and_error_types():
    gold = {"metrics": ["a"], "group_by": [], "time": None}
    assert reward('{"metrics":["a"]}', gold, [{"v": 1}], FakeSemantic()).reward > 1
    assert reward('{"metrics":["b"]}', gold, [{"v": 2}], FakeSemantic()).error_type == "metric_wrong"
    assert reward("not json", gold, [{"v": 1}], FakeSemantic()).error_type == "compile_error"
