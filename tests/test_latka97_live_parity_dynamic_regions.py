"""latka 97 (IMSsensory): live-parity-sweep reads REF_DIR/dynamic-regions.json.

Before latka 97 its registry row declared no ref inputs, so editing the curated
dynamic-regions.json left the input hash unchanged and a cached verdict was reused.
"""
from pathlib import Path

from ui_clone.check_inputs import compute_check_input_hash, get_check_inputs


def _tree(tmp_path: Path) -> tuple[Path, Path]:
    impl = tmp_path / "impl"
    ref = tmp_path / "ref"
    (impl / "src").mkdir(parents=True)
    (impl / "public").mkdir()
    (impl / "src" / "a.js").write_text("export const a = 1;\n", encoding="utf-8")
    (impl / "public" / "x.txt").write_text("x\n", encoding="utf-8")
    ref.mkdir()
    (ref / "regions.json").write_text("{}\n", encoding="utf-8")
    (ref / "dynamic-regions.json").write_text('{"regions": [".a"]}\n', encoding="utf-8")
    return impl, ref


def test_latka97_dynamic_regions_declared() -> None:
    spec = get_check_inputs("live-parity-sweep")
    assert spec is not None
    assert "dynamic-regions.json" in spec.ref


def test_latka97_dynamic_regions_change_invalidates_hash(tmp_path: Path) -> None:
    impl, ref = _tree(tmp_path)
    before = compute_check_input_hash(impl, ref, "live-parity-sweep")
    (ref / "dynamic-regions.json").write_text('{"regions": [".b"]}\n', encoding="utf-8")
    after = compute_check_input_hash(impl, ref, "live-parity-sweep")
    assert before and after and before != after


def test_latka97_impl_side_unchanged() -> None:
    spec = get_check_inputs("live-parity-sweep")
    assert spec is not None
    from ui_clone.check_inputs import PUBLIC, SRC

    assert tuple(spec.impl) == SRC + PUBLIC
