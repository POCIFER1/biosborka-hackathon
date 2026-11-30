"""Evidence checklist, not an automated legal opinion or patentability decision."""

VERSION = "patent-criteria-v1"
SOURCES = {
    "description": "https://www.wipo.int/pct/en/texts/rules/r5.html",
    "unity": "https://www.epo.org/en/legal/guidelines-epc/2026/f_v_3_2_5.html",
    "grouping": "https://www.uspto.gov/web/offices/pac/mpep/s2117.html",
    "written_description": "https://www.uspto.gov/web/offices/pac/mpep/s2163.html",
    "enablement": "https://www.uspto.gov/web/offices/pac/mpep/s2164.html",
    "novelty": "https://www.epo.org/en/legal/guidelines-epc/2026/g_vi_1.html",
}


def assess_patent_criteria(variant: dict) -> dict:
    support = variant.get("support", {})
    compounds = support.get("compounds", [])
    missing_synthesis = [row["compound_id"] for row in compounds
                         if not row.get("synthesis_refs")]
    missing_activity = [row["compound_id"] for row in compounds
                        if not row.get("comparable_record_ids")]
    unobserved = support.get("verified_unobserved_structures")
    return {
        "version": VERSION, "status": "EXPERT_REVIEW_REQUIRED",
        "legal_compliance": "NOT_DETERMINED", "sources": SOURCES,
        "scope_extension": {"unobserved_structure_count": unobserved,
                            "experimental_support_inferred": False},
        "checks": [
            {"criterion": "common_structure_and_use", "status": "EXPERT_REVIEW_REQUIRED",
             "source_keys": ["unity", "grouping"],
             "missing_comparable_activity_ids": missing_activity,
             "question": "Do all alternatives share a supported common use/property and a "
                         "significant structural element or recognised class? MCS is insufficient."},
            {"criterion": "written_description", "status": "EXPERT_REVIEW_REQUIRED",
             "source_keys": ["written_description"],
             "question": "Do representative species or disclosed structural features support "
                         "the claimed genus, including correlations between variable positions?"},
            {"criterion": "enablement", "status": "EXPERT_REVIEW_REQUIRED",
             "source_keys": ["description", "enablement"],
             "missing_confirmed_synthesis_ids": missing_synthesis,
             "question": "Can the claimed scope be made and used without undue experimentation? "
                         "A synthesis link alone does not establish a complete route."},
            {"criterion": "novelty", "status": "NOT_SEARCHED",
             "source_keys": ["novelty"],
             "question": "Assess against dated prior art separately; new combinations relative "
                         "to the input dataset do not establish novelty."},
        ],
    }
