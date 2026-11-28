"""Priority rules that keep the one correct clue alive among crowd-noise clues."""

from app.engines.models import UpstreamHit
from app.jm.clue_extractor import extract_clues_from_hits


def test_social_media_attribution_prefix_not_emitted_as_title():
    """A 'user on X:' attribution prefix and an RT marker are page furniture, not titles."""
    hits = [
        UpstreamHit(
            engine="google_lens",
            title='武器 on X: "RT @mega_muska: でもんじゃ はじまるんじゃ',
            similarity=88.0,
        )
    ]
    _, all_clues = extract_clues_from_hits(hits, max_auto_queries=6)
    titles = [c.query for c in all_clues if c.kind == "title"]

    assert "武器 on" not in titles
    assert not any(q.startswith("RT @") for q in titles)
    assert titles[0] == "でもんじゃ はじまるんじゃ"



def test_navigation_fragment_not_emitted_as_title():
    """Pagination and site-chrome fragments are not work titles."""
    hits = [
        UpstreamHit(engine="google_lens", title="Page 875 of 2733", similarity=88.0),
        UpstreamHit(engine="google_lens", title="画像検索", similarity=78.0),
        UpstreamHit(engine="google_lens", title="コミックDAYS", similarity=78.0),
    ]
    _, all_clues = extract_clues_from_hits(hits, max_auto_queries=6)
    titles = [c.query.strip() for c in all_clues if c.kind == "title"]

    assert "Page 875 of 2733" not in titles
    assert "画像検索" not in titles
    assert "コミックDAYS" not in titles
