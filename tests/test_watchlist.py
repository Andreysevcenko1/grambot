import time
from unittest.mock import patch

import pytest

from grambot.app import GramTonMonitor
from grambot.commands import CommandHandler
from grambot.config import Settings
from grambot.processing.classifier import RuleBasedClassifier
from grambot.sources import NewsItem
from grambot.sources.rss import FeedResult
from grambot.watchlist import active_people, feed_urls, match_people


@pytest.fixture
def watch(monitor):
    settings = Settings(news_mode="watchlist")
    return GramTonMonitor(settings, monitor.storage, monitor.source, RuleBasedClassifier(), monitor.notifier)


def item(title, source="News", minutes=0, url="https://example.com/1"):
    return NewsItem(source, title, "", url, time.time() - minutes * 60)


def test_people_require_relevant_context_and_identified_source():
    people = active_people([])
    assert not match_people("Durov announces TON wallet", "https://example.com", people)
    assert not match_people("Elon Musk launches a rocket", "https://t.me/s/durov", people)
    assert [p.key for p in match_people("A TON wallet", "https://t.me/s/durov", people)] == ["durov"]
    assert [p.key for p in match_people("TON blockchain update", "https://t.me/s/tonblockchain", people)] == ["durov"]
    assert [p.key for p in match_people("TON token update", "https://t.me/s/toncoin", people)] == ["durov"]
    assert not match_people("Elon Musk discusses DOGE", "https://example.com", active_people(["musk"]))
    feeds = feed_urls(people)
    assert "https://t.me/s/WatcherGuru" not in feeds
    assert "https://t.me/s/binance_announcements" not in feeds
    assert "https://trumpstruth.org/feed" not in feeds
    with pytest.raises(ValueError):
        active_people(["typo"])


def test_watch_alerts_only_from_allowlisted_source(watch):
    feed = "https://t.me/s/durov"
    first = item("Durov announces TON wallet", url="https://example.com/one")
    duplicate = item(first.title, source="Watcher Guru", url="https://example.com/two")
    results = [FeedResult(feed, True, [first, duplicate])]
    assert watch._process_feed_results(results, "Poll")[0] == 1
    msg = watch.notifier.sent[-1]
    assert "Павел Дуров → TON" in msg and "Публикация автора" in msg
    assert "Сила:" not in msg and "Возможная причина" not in msg
    news = [FeedResult("https://t.me/s/WatcherGuru", True, [duplicate])]
    assert watch._process_feed_results(news, "Poll")[0] == 0
    assert watch.storage.count_watch_signals() == 1


def test_failed_send_is_retried_and_old_items_ignored(watch):
    post = item("Durov announces a TON wallet", url="https://t.me/durov/1")
    old = item("Elon Musk discusses DOGE", minutes=16, url="https://example.com/old")
    results = [FeedResult("https://t.me/s/durov", True, [post, old])]
    watch.notifier.fail = True
    assert watch._process_feed_results(results, "Poll")[0] == 0
    assert not watch.storage.has_seen(post.item_hash)
    watch.notifier.fail = False
    assert watch._process_feed_results(results, "Poll")[0] == 1
    assert "Публикация автора" in watch.notifier.sent[-1]
    assert not watch.storage.has_seen(old.item_hash)


def test_official_account_and_mute(watch):
    post = item("TON Foundation announces new network feature", url="https://t.me/tonblockchain/123")
    result = [FeedResult("https://t.me/s/tonblockchain", True, [post])]
    watch.storage.set_value("muted_until", str(time.time() + 300))
    assert watch._process_feed_results(result, "Poll")[0] == 0
    watch.storage.set_value("muted_until", None)
    fresh_post = item("TON Foundation announces network update", url="https://t.me/tonblockchain/124")
    assert watch._process_feed_results(
        [FeedResult("https://t.me/s/tonblockchain", True, [fresh_post])], "Poll"
    )[0] == 1
    assert "Официальный аккаунт проекта" in watch.notifier.sent[-1]


def test_watch_mode_disables_market_and_commands(watch):
    assert not watch.onchain_enabled and not watch.futures_enabled and not watch.whale_alert_enabled
    handler = CommandHandler(watch, watch.notifier)
    assert "выключен" in handler.cmd_price([])
    assert "Павел Дуров → TON" in handler.cmd_watchlist([])
    assert "выключены" in handler.cmd_status([])
    with patch.object(watch, "poll_price") as price, patch.object(watch, "poll_news_once", return_value=0):
        watch.run_once()
        price.assert_not_called()


def test_watch_commands_exclude_legacy_history(watch):
    watch.storage.record_signal("news", "old classic headline", None, None, None, 1, None)
    handler = CommandHandler(watch, watch.notifier)
    assert "Сигналов за 24ч: 0" in handler.cmd_status([])
    assert "пока нет" in handler.cmd_recent([])


def test_item_failure_does_not_block_other_items(watch):
    first = item("Durov announces TON wallet", url="https://example.com/1")
    second = item("Durov announces another TON wallet feature", url="https://t.me/durov/2")
    original = watch._process_watch_item

    def process(post, feed):
        if post is first:
            raise ValueError("bad item")
        return original(post, feed)

    with patch.object(watch, "_process_watch_item", side_effect=process):
        assert watch._process_watch_results([FeedResult("https://t.me/s/durov", True, [first, second])]) == 1


def test_default_config_is_watchlist(monkeypatch):
    monkeypatch.delenv("NEWS_MODE", raising=False)
    monkeypatch.delenv("POLL_INTERVAL_SECONDS", raising=False)
    monkeypatch.setenv("WATCHLIST_AGGREGATOR_FEEDS", "https://t.me/s/WatcherGuru")
    settings = Settings.from_env()
    assert settings.news_mode == "watchlist"
    assert settings.poll_interval_seconds == 60
    assert "https://t.me/s/WatcherGuru" not in feed_urls(active_people(settings.watchlist_disable))
