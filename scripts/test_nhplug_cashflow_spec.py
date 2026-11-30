import json
from pathlib import Path


def test_cashflow_spec_contains_only_the_readonly_official_endpoint():
    path = Path(__file__).with_name('nhplug-cashflow.openapi.json')
    spec = json.loads(path.read_text(encoding='utf-8'))
    assert list(spec['paths']) == ['/common/inquiry/v1/depositWithdrawal']
    operation = spec['paths']['/common/inquiry/v1/depositWithdrawal']['post']
    assert operation['operationId'] == 'commonInquiryDepositWithdrawal'
    fields = operation['requestBody']['content']['application/json']['schema']['properties']['Input_0']
    assert set(fields['required']) == {'iqr_tp_cd', 'act_no', 'iqr_sta_dt', 'iqr_end_dt', 'act_trd_dtl_cd'}


def test_install_is_idempotent_and_does_not_touch_other_specs(tmp_path):
    from nhplug_cashflow_spec import install

    specs = tmp_path / 'specs'
    specs.mkdir()
    original = specs / 'krstock.openapi.json'
    original.write_text('original')
    result = install(tmp_path)
    assert result.name == 'common-cashflow.openapi.json'
    assert json.loads(result.read_text()) == json.loads(
        Path(__file__).with_name('nhplug-cashflow.openapi.json').read_text())
    assert install(tmp_path) == result
    assert original.read_text() == 'original'
