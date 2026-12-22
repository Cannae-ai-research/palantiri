from palantiri.live.agent import seen_size
from palantiri.user_apps import prompt_note, use_default_apps


def test_other_browser_becomes_the_users(monkeypatch):
    monkeypatch.setenv("PALANTIRI_DEFAULT_BROWSER", "Google Chrome")
    assert use_default_apps(['open "Safari"', "press cmd+l"]) == ['open "Google Chrome"', "press cmd+l"]
    assert use_default_apps(['open "Notes"']) == ['open "Notes"']
    assert use_default_apps(['open "https://youtube.com"']) == ['open "https://youtube.com"']


def test_named_browser_is_kept(monkeypatch):
    monkeypatch.setenv("PALANTIRI_DEFAULT_BROWSER", "Google Chrome")
    assert use_default_apps(['open "Safari"'], "open this in Safari please") == ['open "Safari"']


def test_unknown_default_changes_nothing(monkeypatch):
    monkeypatch.delenv("PALANTIRI_DEFAULT_BROWSER", raising=False)
    monkeypatch.delenv("PALANTIRI_DEFAULT_MAIL", raising=False)
    assert use_default_apps(['open "Safari"']) == ['open "Safari"']
    assert prompt_note() == ""


def test_prompt_names_the_browser(monkeypatch):
    monkeypatch.setenv("PALANTIRI_DEFAULT_BROWSER", "Arc")
    assert "Arc" in prompt_note()


def test_seen_size_matches_model_view():
    assert seen_size(1931, 2048) == (768, 815)
    assert seen_size(2940, 1912) == (1181, 768)
    assert seen_size(640, 400) == (640, 400)


def test_open_takes_the_instant_path_only_for_installed_apps():
    from palantiri import instant

    apps = frozenset({"notes", "google chrome"})

    def m(text):
        return instant.match(text, app=None, platform="macos", last_scroll=None, now=0, apps=apps)

    assert m("open notes").text == "notes"
    assert m("open youtube.com").text == "https://youtube.com"        # a link is always instant
    assert m("open youtub") is None and m("open youtube") is None      # the model works these out
