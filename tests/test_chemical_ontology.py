import pytest

from backend.app.chemical_ontology import belongs


@pytest.mark.parametrize(("class_id", "positive", "negative"), [
    ("HALOGEN", "Br[*:1]", "CC[*:1]"),
    ("ALKYL", "CCC[*:1]", "C=C[*:1]"),
    ("ARYL", "c1ccccc1[*:1]", "c1ncccc1[*:1]"),
    ("HETEROARYL", "c1ncccc1[*:1]", "C1CCCCC1[*:1]"),
])
def test_class_boundaries(class_id, positive, negative):
    assert belongs(positive, class_id)
    assert not belongs(negative, class_id)
    assert not belongs("[*:1]CC[*:2]", class_id)


def test_alkyl_is_bounded_and_does_not_include_cycloalkyl_or_charged_species():
    assert not belongs("CCCCCCC[*:1]", "ALKYL")
    assert not belongs("C1CCCCC1[*:1]", "ALKYL")
    assert not belongs("[CH2-][*:1]", "ALKYL")
