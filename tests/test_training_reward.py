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


def test_reward_ordered_tolerates_ties_but_rejects_wrong_order():
    gold = {"metrics": ["a"], "group_by": ["g"], "order_by": [{"metric": "a", "desc": True}], "time": None}

    class Sem:
        def __init__(self, rows):
            self.rows = rows

        def compile(self, q):
            return "SELECT 1"

        def execute_sync(self, sql, limit=1000):
            return self.rows

    q = '{"metrics":["a"],"group_by":["g"],"order_by":[{"metric":"a","desc":true}]}'
    tied = [{"g": "x", "a": 5}, {"g": "y", "a": 5}, {"g": "z", "a": 1}]
    # ties may come back in either order
    assert reward(q, gold, tied, Sem(tied)).reward == 1.1
    assert reward(q, gold, tied, Sem([tied[1], tied[0], tied[2]])).reward == 1.1
    # a sequence that is not sorted by the order_by key is rejected
    unsorted = [{"g": "z", "a": 1}, {"g": "x", "a": 5}, {"g": "y", "a": 5}]
    assert reward(q, gold, tied, Sem(unsorted)).reward < 1.1
