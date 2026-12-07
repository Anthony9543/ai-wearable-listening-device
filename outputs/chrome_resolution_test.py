"""Synthetic Chrome resolver tests, independent of installed browsers."""
from dashboard_layout_smoke import find_chrome


def check():
    calls = []
    x64 = "C:/Program Files/Google/Chrome/Application/chrome.exe"
    x86 = "C:/Program Files (x86)/Google/Chrome/Application/chrome.exe"

    def which(name):
        calls.append(name)
        return "/fake/chromium" if name == "chromium" else None

    assert find_chrome({"WEARABLE_CHROME_PATH": "/override"}, which, lambda path: path == "/override") == "/override"
    assert calls == []
    assert find_chrome({"WEARABLE_CHROME_PATH": "/bad"}, which, lambda path: path == x64) == "/fake/chromium"
    assert calls == ["chrome", "google-chrome", "google-chrome-stable", "chromium"]
    assert find_chrome({}, lambda _: None, lambda path: path in (x64, x86)) == x64
    assert find_chrome({}, lambda _: None, lambda path: path == x86) == x86
    assert find_chrome({}, lambda _: None, lambda _: False) is None
    print("PASS Chrome override, PATH order, Windows fallbacks, and missing Chrome")


if __name__ == "__main__":
    check()
