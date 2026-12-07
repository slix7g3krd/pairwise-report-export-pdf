import pytest
import fullstack.reportpdf as mod

CASES = [
    ("rep_header_repeat", (1,)),
    ("rep_pagination_height", (1,)),
    ("rep_font_embed", (1,)),
    ("rep_chart_scale", (1,)),
    ("rep_orientation_param", (1,)),
    ("rep_page_number", (1,)),
    ("load_reportpdf", (1,)),
    ("build_reportpdf", (1,)),
    ("render_reportpdf", (1,)),
    ("validate_reportpdf", (1,)),
    ("metrics_reportpdf", (1,)),
    ("audit_reportpdf", (1,)),
    ("fallback_reportpdf", (1,)),
    ("determinism_reportpdf", (1,)),
    ("replay_reportpdf", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None
