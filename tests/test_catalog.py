import json
from importlib.resources import files

import pytest

from wdo_monster.db import strategy_hash, validate_code
from wdo_monster.models import StrategyParams
from wdo_monster.runner import Runner


CATALOG = json.loads(files('wdo_monster').joinpath('catalog.json').read_text(encoding='utf-8'))


def test_initial_catalog_has_seven_unique_strategies():
    assert len(CATALOG) == len({s['name'] for s in CATALOG}) == 7
    assert len({s['hash'] for s in CATALOG}) == 7


@pytest.mark.parametrize('strategy', CATALOG, ids=[s['name'] for s in CATALOG])
def test_catalog_snapshots_have_valid_hash_and_execute(strategy):
    params = StrategyParams.model_validate(strategy['params']).model_dump(mode='json')
    assert strategy_hash(strategy['code'], params) == strategy['hash']
    assert 'max_contracts' not in params
    assert 'from wdo_monster' not in strategy['code']
    validate_code(strategy['code'])
    with Runner(strategy['code'], params) as runner:
        assert runner.evaluate({'bars': [], 'day': '2026-10-30'}).side == 'none'
