import pytest

from wdo_monster.db import strategy_hash, validate_code
from wdo_monster.runner import Runner
from strategy_examples import SEEDS
from wdo_monster.strategies import seed_code, seed_params


def test_code_saved_validation_does_not_execute():
    validate_code(
        "raise RuntimeError('must not run')\ndef on_bar(context,state,params): return {'side':'none'}"
    )
    with pytest.raises(ValueError):
        validate_code("def wrong(): pass")


def test_hash_binds_code_and_parameters():
    assert strategy_hash("x", {"b": 2, "a": 1}) == strategy_hash("x", {"a": 1, "b": 2})
    assert strategy_hash("x", {"a": 1}) != strategy_hash("x", {"a": 2})


def test_runner_validates_signals_and_keeps_state():
    code = """def on_bar(context,state,params):
    state['n'] = state.get('n',0)+1
    return {'side':'none'}
"""
    with Runner(code, {}) as runner:
        assert runner.evaluate({}).side == "none"
        assert runner.state == {"n": 1}
        runner.set_state({"n": 7})
        runner.evaluate({})
        assert runner.state == {"n": 8}


def test_runner_times_out_without_hanging_core():
    code = "def on_bar(context,state,params):\n    while True: pass"
    with Runner(code, {}, timeout=0.1) as runner:
        with pytest.raises(TimeoutError):
            runner.evaluate({})


def test_bad_signal_is_rejected():
    code = "def on_bar(context,state,params): return {'side':'buy','stop_distance':0,'target_distance':1}"
    with Runner(code, {}) as runner:
        with pytest.raises(RuntimeError, match="stop"):
            runner.evaluate({})


@pytest.mark.parametrize("seed", SEEDS, ids=[s[1] for s in SEEDS])
def test_all_seed_modules_use_same_contract(seed):
    with Runner(seed_code(seed), seed_params(seed).model_dump(mode="json")) as runner:
        assert runner.evaluate({"bars": []}).side == "none"
