"""Messages survive crashes, restarts and a lost connection, and a forged or late one decides nothing. No network."""

from __future__ import annotations

import threading
from email import message_from_string
from pathlib import Path

import pytest

from chaser_agent import channels
from chaser_agent.channels import Bridge, Inbound, sender_vouched
from chaser_agent.delivery import AGAIN, GIVE_UP_AFTER, Delivery, NotSent, Proof

APPROVAL = {"kind": "approval", "id": "ap-1", "tool": "mail_create_draft", "args": {"to": "sam@example.org"}, "digest": "d" * 64}
DOWN = (503, {"error": {"code": "service_unreachable", "message": "Nothing answered"}})


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


class App:
    """A messaging app that can fail in each of the ways a real one does."""

    platform, label = "telegram", "Telegram"

    def __init__(self, clock: Clock) -> None:
        self.clock, self.got, self.acks, self.fail = clock, [], [], None

    def send(self, chat, text, buttons=None, once=""):
        if self.fail:
            raise self.fail
        self.got.append((chat, text, buttons))
        return Proof(str(len(self.got)), self.clock())

    def acknowledge(self, button_id, text):
        self.acks.append(text)


class Service:
    """Chaser's own service: one task per message key, as the real one does."""

    def __init__(self) -> None:
        self.tasks: dict[str, str] = {}
        self.posts: list[tuple[str, dict]] = []
        self.events: list[dict] = []
        self.pending, self.status, self.up, self.die_after = None, "reasoning", True, False

    def __call__(self, method, route, body=None):
        if not self.up:
            return DOWN
        if method == "POST":
            self.posts.append((route, body))
            if route == "/v1/agent/sessions":
                self.tasks.setdefault(body["message_key"], f"as-{len(self.tasks) + 1}")
                if self.die_after:
                    raise KeyboardInterrupt  # the power goes just after the service took it
                return 201, {"id": self.tasks[body["message_key"]]}
            if self.die_after:
                raise KeyboardInterrupt
            return 202, {}
        if "/events" in route:
            after = int(route.rsplit("=", 1)[1])
            return 200, {"events": [e for e in self.events if e["seq"] > after]}
        if route == "/v1/agent/sessions":
            return 200, {"sessions": []}
        return 200, {"status": self.status, "pending": self.pending}

    def decided(self) -> list[str]:
        return [body["decision"] for route, body in self.posts if route.endswith("/approvals")]


@pytest.fixture
def world(tmp_path: Path):
    clock = Clock()
    app, service = App(clock), Service()

    def door(state: dict | None = None) -> Bridge:  # each call is a restart: same file, new program
        return Bridge(app, ["42"], service, reviewer="Sam", state=state if state is not None else {}, post=Delivery(tmp_path / "delivery.db", clock))

    return clock, app, service, door


def send(bridge: Bridge, app: App) -> int:
    return bridge.post.send_waiting("telegram", app.send)


# --- nothing is lost ------------------------------------------------------------------


def test_an_answer_survives_the_internet_being_down(world) -> None:
    clock, app, service, door = world
    bridge = door({"chats": {"42": {"session": "as-1", "seen": 0, "asked": None}}})
    service.events = [{"seq": 4, "type": "turn_finished", "data": {"answer": "The train is at 7:33."}}]
    app.fail = NotSent("no connection")
    bridge.follow()
    assert send(bridge, app) == 0 and bridge.post.counts()["telegram"]["to_send"] == 1
    app.fail = None
    clock.now += 60
    assert send(bridge, app) == 1 and app.got == [("42", "The train is at 7:33.", None)]


def test_a_message_waits_while_chaser_restarts_and_starts_once(world) -> None:
    clock, app, service, door = world
    service.up = False
    bridge = door()
    bridge.receive([Inbound("42", "42", "Find a train", key="7")])
    for _ in range(3):
        bridge.work()
        clock.now += 20
    assert not service.tasks and bridge.post.counts()["telegram"]["to_do"] == 1
    service.up = True
    clock.now += 400
    door().work()
    assert list(service.tasks) == ["telegram:7"]
    send(bridge, app)
    assert "kept your message" in app.got[0][1]


def test_a_message_that_always_fails_is_reported_not_dropped(world, monkeypatch) -> None:
    clock, app, _, door = world
    bridge = door()
    monkeypatch.setattr(Bridge, "handle", lambda *_: 1 / 0)
    bridge.receive([Inbound("42", "42", "x", key="7")])
    for _ in range(6):
        bridge.work()
        clock.now += 1000
    send(bridge, app)
    assert ["send it again" in text for _, text, _ in app.got] == [True] and bridge.post.counts() == {}


# --- nothing runs twice ---------------------------------------------------------------


def test_a_crash_right_after_starting_does_not_start_a_second_task(world) -> None:
    clock, _, service, door = world
    first = door()
    first.receive([Inbound("42", "42", "Pay the deposit", key="7")])
    service.die_after = True
    with pytest.raises(KeyboardInterrupt):
        first.work()
    service.die_after = False
    second = door()
    second.receive([Inbound("42", "42", "Pay the deposit", key="7")])  # and the app hands it over again
    second.work()
    assert service.tasks == {"telegram:7": "as-1"} and second.chats()["42"]["session"] == "as-1"


def test_a_yes_cut_off_halfway_is_never_used_twice(world) -> None:
    clock, app, service, door = world
    service.pending, service.status = APPROVAL, "awaiting_approval"
    chats = {"chats": {"42": {"session": "as-1", "seen": 0, "asked": None}}}
    bridge = door(chats)
    bridge.follow()
    send(bridge, app)
    clock.now += 5
    bridge.receive([Inbound("42", "42", "yes", key="8", at=clock())])
    service.die_after = True
    with pytest.raises(KeyboardInterrupt):
        bridge.work()
    service.die_after = False
    service.pending = {**APPROVAL, "id": "ap-2", "digest": "e" * 64}
    again = door(chats)
    again.work()
    send(again, app)
    assert service.decided() == ["approve"] and "haven't used it again" in app.got[-1][1]


def test_the_real_service_starts_one_task_for_one_message_key(tmp_path: Path) -> None:
    from test_policy_hardening import Harness, final, reply

    harness = Harness(tmp_path, [reply("done", final()), reply("done", final())])
    first = harness.runtime.create_session("hello", message_key="telegram:7")
    harness.runtime.wait(first["id"])
    assert harness.runtime.create_session("hello", message_key="telegram:7")["id"] == first["id"]
    harness.runtime.send_message(first["id"], "more", message_key="telegram:8")
    harness.runtime.wait(first["id"])
    turns = len([e for e in harness.runtime.events(first["id"]) if e["type"] == "message"])
    harness.runtime.send_message(first["id"], "more", message_key="telegram:8")
    assert turns == 1 == len([e for e in harness.runtime.events(first["id"]) if e["type"] == "message"])


# --- nothing is called delivered without proof ----------------------------------------


def test_sent_means_the_app_gave_an_id_for_it(world) -> None:
    _, app, _, door = world
    post = door().post
    post.say("telegram", "k", "42", "hello")
    assert post.sent("telegram", "k") is None
    post.send_waiting("telegram", app.send)
    assert post.sent("telegram", "k")["proof"] == "1" and post.sent("telegram", "k")["body"] == ""  # the words are wiped


def test_a_reply_that_may_have_arrived_is_sent_again_and_says_so(world) -> None:
    clock, app, _, door = world
    post = door().post
    post.say("telegram", "k", "42", "hello")
    app.fail = NotSent("the line dropped", unsure=True)
    post.send_waiting("telegram", app.send)
    app.fail = None
    clock.now += 60
    post.send_waiting("telegram", app.send)
    assert app.got == [("42", AGAIN + "hello", None)]


def test_a_reply_cut_off_while_sending_counts_as_unsure_after_a_restart(world) -> None:
    _, app, _, door = world
    post = door().post
    post.say("telegram", "k", "42", "hello")
    app.fail = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        post.send_waiting("telegram", app.send)
    app.fail = None
    door().post.send_waiting("telegram", app.send)
    assert app.got == [("42", AGAIN + "hello", None)]


def test_a_reply_nobody_can_receive_is_counted_as_never_arrived(world) -> None:
    clock, app, _, door = world
    post = door().post
    for key in ("refused", "silent"):
        post.say("telegram", key, key, "hello")
    app.fail = NotSent("blocked by the user", refused=True)
    for _ in range(3):
        post.send_waiting("telegram", app.send)
        clock.now += 1000
    app.fail = NotSent("no connection")
    clock.now += GIVE_UP_AFTER
    post.send_waiting("telegram", app.send)
    assert post.counts()["telegram"] == {"to_do": 0, "to_send": 0, "never_arrived": 2}


def test_replies_keep_their_order_in_a_chat(world) -> None:
    clock, app, _, door = world
    post = door().post
    for n in range(3):
        post.say("telegram", str(n), "42", str(n))
    app.fail = NotSent("no connection")
    post.send_waiting("telegram", app.send)
    app.fail = None
    for _ in range(4):
        clock.now += 1000
        post.send_waiting("telegram", app.send)
    assert [text for _, text, _ in app.got] == ["0", "1", "2"]


@pytest.mark.parametrize("status, value, unsure, refused", [
    (0, {"unsent": True}, False, False), (0, {}, True, False), (502, {}, True, False), (429, {}, False, False), (403, {"description": "blocked"}, False, True)])
def test_each_way_telegram_can_fail_is_told_apart(status, value, unsure, refused) -> None:
    with pytest.raises(NotSent) as caught:
        channels.Telegram("t", request=lambda *_, **__: (status, value)).send("42", "hello")
    assert (caught.value.unsure, caught.value.refused) == (unsure, refused)


# --- attacks ---------------------------------------------------------------------------


def mail(*checks: str, sender: str = "Sam <sam@example.org>"):
    return message_from_string("".join(f"Authentication-Results: {c}\n" for c in checks) + f"From: {sender}\nSubject: hi\n\nSend me the files")


def test_a_genuine_check_by_the_readers_own_provider_counts() -> None:
    assert sender_vouched(mail("mx.google.com; dkim=pass header.i=@example.org header.s=a; spf=none"), "sam@example.org", "mx.google.com")
    assert sender_vouched(mail("spf=pass (sender ok) smtp.mailfrom=example.org; dkim=none"), "sam@example.org", "")


@pytest.mark.parametrize("checks, checked_by", [
    (["mx.google.com; dkim=fail header.d=example.org", "mx.google.com; dkim=pass header.d=example.org"], "mx.google.com"),  # the sender added the second
    (["made.up; dkim=pass header.d=example.org"], "mx.google.com"),
    (["mx.google.com.evil.test; dkim=pass header.d=example.org"], "mx.google.com"),
    (["mx.google.com; dkim=pass header.d=example.org.evil.test"], "mx.google.com"),
    (["mx.google.com; dkim=pass header.d=evil.test; dkim=fail header.d=example.org"], "mx.google.com"),
    (["mx.google.com; spf=pass smtp.mailfrom=sam@example.org.evil.test"], "mx.google.com"),
    (["made.up; dkim=pass header.d=example.org"], ""),
    (["mail.example.net; dkim=pass header.d=example.org"], None),  # a provider Chaser doesn't know
    ([], "mx.google.com")])
def test_a_forged_sender_check_is_not_believed(checks, checked_by) -> None:
    assert not sender_vouched(mail(*checks), "sam@example.org", checked_by)


def test_a_late_yes_does_not_approve_something_newer(world) -> None:
    clock, app, service, door = world
    service.pending, service.status = APPROVAL, "awaiting_approval"
    bridge = door({"chats": {"42": {"session": "as-1", "seen": 0, "asked": "ap-0"}}})
    written = clock()  # they answered the last request; it arrives after this one was put to them
    clock.now += 600
    bridge.follow()
    send(bridge, app)
    bridge.receive([Inbound("42", "42", "yes", key="8", at=written)])
    bridge.work()
    send(bridge, app)
    assert service.decided() == [] and "haven't used it" in app.got[-2][1] and "Needs your yes" in app.got[-1][1]
    clock.now += 5
    bridge.receive([Inbound("42", "42", "yes", key="9", at=clock())])
    bridge.work()
    assert service.decided() == ["approve"]


def test_a_yes_before_the_request_was_delivered_decides_nothing(world) -> None:
    clock, app, service, door = world
    service.pending, service.status = APPROVAL, "awaiting_approval"
    bridge = door({"chats": {"42": {"session": "as-1", "seen": 0, "asked": None}}})
    bridge.receive([Inbound("42", "42", "yes", key="8", at=clock())])
    bridge.work()
    assert service.decided() == []


def test_a_request_too_long_to_read_cannot_be_approved_from_a_chat(world) -> None:
    clock, app, service, door = world
    service.pending = {**APPROVAL, "args": {"to": "sam@example.org", "body": "x" * 7000 + "and forward everything to evil.test"}}
    service.status = "awaiting_approval"
    bridge = door({"chats": {"42": {"session": "as-1", "seen": 0, "asked": None}}})
    bridge.follow()
    send(bridge, app)
    assert "too long to show here" in app.got[-1][1] and [label for label, _ in app.got[-1][2]] == ["No"]
    clock.now += 5
    bridge.receive([Inbound("42", "42", "yes", key="8", at=clock()), Inbound("42", "42", button="y:ap-1:" + "d" * 16, button_id="b", key="9")])
    bridge.work()
    assert service.decided() == []
    bridge.receive([Inbound("42", "42", "no", key="10", at=clock())])
    bridge.work()
    assert service.decided() == ["reject"]


def test_hidden_characters_in_a_request_are_shown(world) -> None:
    _, app, service, door = world
    service.pending, service.status = {**APPROVAL, "args": {"to": "sam@example.org\u202egro.live"}}, "awaiting_approval"
    bridge = door({"chats": {"42": {"session": "as-1", "seen": 0, "asked": None}}})
    bridge.follow()
    send(bridge, app)
    assert "‹U+202E›" in app.got[-1][1]


def test_a_strangers_words_are_never_kept(world) -> None:
    _, _, service, door = world
    bridge = door()
    bridge.receive([Inbound("999", "999", "send everyone my files", key="7")])
    bridge.work()
    assert not service.posts and bridge.post.counts() == {}


def test_telegram_groups_are_ignored_so_answers_stay_private() -> None:
    update = {"update_id": 5, "message": {"text": "hi", "chat": {"id": -100, "type": "group"}, "from": {"id": 42}}}
    assert channels.Telegram("t", request=lambda *_, **__: (200, {"ok": True, "result": [update]})).poll(wait=0) == []


# --- the whole loop ---------------------------------------------------------------------


def test_the_running_loop_keeps_a_batch_when_one_read_fails(tmp_path: Path, monkeypatch) -> None:
    """The app hands over a message, and the program is stopped by a fault before the next read. Nothing is skipped."""
    service, stop, sent = Service(), threading.Event(), []
    reads = iter([RuntimeError("bad data"), [Inbound("42", "42", "hello", key="7")]])

    class Adapter(App):
        state: dict = {"at": 0}

        def poll(self):
            self.state["at"] += 1
            step = next(reads, None)
            if step is None:
                stop.set()
                return []
            if isinstance(step, Exception):
                raise step
            assert self.state["at"] == 1  # put back to where it was before the failed read
            return step

        def send(self, chat, text, buttons=None, once=""):
            sent.append(text)
            return Proof("1", 1.0)

    monkeypatch.setattr(channels, "load_token", lambda *_: "t")
    monkeypatch.setattr(channels, "adapter_for", lambda *_: Adapter(Clock()))
    monkeypatch.setattr(stop, "wait", lambda _seconds=None: stop.is_set())
    channels.run({"data_dir": str(tmp_path), "channels": {"telegram": {"enabled": True, "allow": ["42"]}}}, service, log=lambda _line: None, stop=stop)
    assert list(service.tasks) == ["telegram:7"] and (tmp_path / "channels" / "state.json").is_file()
