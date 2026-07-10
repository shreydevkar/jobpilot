from jobpilot.score import title_filter

PROFILE_EXCLUSIONS = ["Senior", "Staff", "Principal", "Lead ", "Manager", "Director"]


def test_keeps_new_grad_titles():
    for title in [
        "Software Engineer, New Grad",
        "New Grad 2026: Software Engineer",
        "Data Scientist I",
        "Backend Engineer",
        "Project Finance Analyst",
        "Quantitative Researcher",
    ]:
        assert title_filter.exclusion_reason(title, PROFILE_EXCLUSIONS) is None, title


def test_excludes_senior_titles():
    for title in ["Senior Software Engineer", "Staff Engineer", "Principal Scientist",
                  "Engineering Manager", "Director of Data", "Sr. Backend Engineer",
                  "Head of Platform", "Distinguished Engineer"]:
        assert title_filter.is_excluded(title, PROFILE_EXCLUSIONS), title


def test_member_of_technical_staff_is_not_senior():
    """Contains 'staff' but is an IC role at Anthropic/OpenAI — must survive."""
    assert title_filter.exclusion_reason("Member of Technical Staff", PROFILE_EXCLUSIONS) is None
    assert title_filter.exclusion_reason("Member of Technical Staff, Inference", PROFILE_EXCLUSIONS) is None


def test_word_boundaries_do_not_overmatch():
    # 'SRE' contains 'sr', 'Leadership' contains 'lead' — neither is senior.
    assert title_filter.exclusion_reason("SRE, New Grad", PROFILE_EXCLUSIONS) is None
    assert title_filter.exclusion_reason("Software Engineer, Design Systems", PROFILE_EXCLUSIONS) is None


def test_excludes_off_track_roles():
    for title in ["Technical Recruiter", "Product Manager", "Product Designer",
                  "Account Executive", "Software Engineering Intern", "Research Scientist, PhD"]:
        assert title_filter.is_excluded(title), title


def test_reason_is_human_readable():
    reason = title_filter.exclusion_reason("Senior Software Engineer")
    assert "senior-level title" in reason and "senior" in reason


def test_profile_exclusions_are_applied():
    reason = title_filter.exclusion_reason("Software Engineer, Growth", ["Growth"])
    assert reason is not None and "profile exclusion" in reason
