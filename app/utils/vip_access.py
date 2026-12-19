"""Single source of truth for what each VIP package type unlocks.

Ported from the Vietnam tree (ielts-main-nov). `package_type = 'all_skills'`
predates paid Writing, so "ALL SKILLS" only ever meant **Listening + Reading**.
Writing VIP comes only from a `single_skill` package with `skill_type = 'writing'`.

Import `package_covers()` instead of re-implementing the filter inline.
"""
from sqlalchemy import and_, or_

from app.models.models import VIPPackage

# The only skills the legacy "ALL SKILLS" bundle actually covers.
ALL_SKILLS_COVERS = ("listening", "reading")

# 'full_skills' (added 2026-12-19, ported from VN) is the real "VIP ALL" bundle: all
# four skills. A NEW package_type on purpose — widening 'all_skills' would hand
# Speaking VIP to every legacy Listening + Reading subscriber for free.
FULL_SKILLS = "full_skills"
FULL_SKILLS_COVERS = ("listening", "reading", "writing", "speaking")

VALID_PACKAGE_TYPES = ("all_skills", "single_skill", FULL_SKILLS)


def package_skills(package_type, skill_type) -> list:
    """Skills one package unlocks, as a plain list (for labels / status maps)."""
    if package_type == FULL_SKILLS:
        return list(FULL_SKILLS_COVERS)
    if package_type == "all_skills":
        return list(ALL_SKILLS_COVERS)
    return [skill_type] if skill_type else []


def stacking_cover(package):
    """Filter for the active subs a NEW purchase of `package` should queue behind.

    single_skill -> any sub covering that skill (incl. all_skills / full_skills).
    bundles      -> only subs of the same bundle type, so buying VIP All never waits
                    behind a lone single-skill sub.
    """
    if package.package_type == "single_skill":
        return package_covers(package.skill_type)
    return VIPPackage.package_type == package.package_type

# ExamSection.section_type → VIP skill_type. A Writing section is stored as 'essay',
# so comparing section_type directly against skill_type silently never matches.
SECTION_TO_SKILL = {"listening": "listening", "reading": "reading", "essay": "writing"}


def package_covers(skill: str):
    """SQLAlchemy filter selecting packages that unlock `skill`.

    `skill` is a VIP skill_type ('listening' | 'reading' | 'writing') — map an
    ExamSection.section_type through SECTION_TO_SKILL first.
    """
    single = and_(VIPPackage.package_type == "single_skill", VIPPackage.skill_type == skill)
    clauses = [single]
    if skill in FULL_SKILLS_COVERS:
        clauses.append(VIPPackage.package_type == FULL_SKILLS)
    if skill in ALL_SKILLS_COVERS:
        clauses.append(VIPPackage.package_type == "all_skills")
    return or_(*clauses)
