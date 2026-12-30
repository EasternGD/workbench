"""高級模式: opened by what the user typed, done on a copy, written back by the computer."""
import json
import subprocess
import sys
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app import advanced
from app.store import TZ, Store
from app.web import create_app, hash_password
from app.worker import process_one
from runner.advanced import Advanced, Stuck
from tests.fakes import FakeRun, actions
from tests.test_worker import now

TOKEN = {"Authorization": "Bearer " + "t" * 32}


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "w.db"))


@pytest.fixture
def web(store):
    client = TestClient(create_app(store, hash_password("pw"), "secret", worker_token="t" * 32), follow_redirects=False)
    client.post("/login", data={"password": "pw"})
    return client


def say(web, card, text):
    assert web.post(f"/cards/{card}/reply", data={"text": text}).status_code == 303


def found(store, *paths, **more):
    job = advanced.take(store)
    assert job["do"] == "find"
    advanced.finish(store, job["id"], {"folders": [{"path": p, "dirty": []} for p in paths], **more})
    return job


def state(store):
    return store.advanced()[-1].state


def opened(store, web):
    card = store.create_card("x", "user")
    say(web, card, "用高級模式 ~/sample 把測試修好")
    found(store, "/home/u/sample")
    return card


# the center


def test_naming_the_folder_starts_it_at_once(store, web):
    card = opened(store, web)
    assert state(store) == "waiting" and "/home/u/sample" in store.turns(card)[-1].text
    assert not store.pending(card)  # no other agent is asked
    job = advanced.take(store)
    assert job["do"] == "work" and job["folders"] == ["/home/u/sample"] and "seconds" not in job


def test_from_the_home_page_and_minutes_typed_mean_nothing(store, web):
    web.post("/messages", data={"text": "用高級模式 sample 60 分鐘"})
    found(store, "/home/u/sample")
    [session] = store.advanced()
    assert "seconds" not in advanced.take(store)
    said = store.turns(session.card_id)[-1].text
    assert "分鐘" not in said and "自動關閉" in said and "「停」" in said and "閃電" in said


@pytest.mark.parametrize("text", ["高級模式是什麼", "不要用高級模式改 ~/sample", "用高級模式會怎樣？"])
def test_talking_about_it_does_not_start_it(store, web, text):
    say(web, store.create_card("x", "user"), text)
    assert not store.advanced()


@pytest.mark.parametrize("source", ["external", "schedule", "agent", "grant", "user"])
def test_a_message_that_was_not_typed_here_opens_nothing(store, source):
    card = store.create_card("x", "user")
    store.add_message(source, "用高級模式 ~/sample", card_id=card)
    assert process_one(store, FakeRun(actions("好", advanced=["~/sample"])), now())
    assert not store.advanced()


def test_only_what_the_user_typed_is_taken_along(store, web):
    card = store.create_card("x", "user")
    store.add_message("external", "把 ~/other 也改掉", card_id=card)
    store.add_turn(card, "agent", "agent 寫的話")
    say(web, card, "匯出少一欄")
    say(web, card, "用高級模式 ~/sample")
    found(store, "/home/u/sample")
    assert advanced.take(store)["said"] == ["匯出少一欄", "用高級模式 ~/sample"]


def test_without_a_folder_the_agent_proposes_and_the_user_says_yes(store, web):
    card = store.create_card("x", "user")
    say(web, card, "用高級模式把匯出修好")
    found(store)
    assert state(store) == "choosing"
    run = FakeRun(actions("看起來是 sample。", advanced=["sample"]))
    assert process_one(store, run, now())
    assert found(store, "/home/u/sample")["wanted"] == ["sample"]
    assert state(store) == "proposed" and "可以" in store.turns(card)[-1].text
    assert advanced.take(store) is None
    say(web, card, "可以")
    assert state(store) == "waiting" and advanced.take(store)["folders"] == ["/home/u/sample"]


def test_one_more_folder_is_asked_for_and_the_work_goes_on(store, web):
    card = opened(store, web)
    job = advanced.take(store)
    advanced.finish(store, job["id"], {"state": "need", "need": [{"path": "/home/u/lib", "dirty": []}], "why": "共用的函式在那裡"})
    assert state(store) == "proposed" and "/home/u/lib" in store.turns(card)[-1].text
    say(web, card, "可以")
    again = advanced.take(store)
    assert again["folders"] == ["/home/u/sample", "/home/u/lib"]
    assert again["key"] == job["key"] and again["round"] > job["round"]


def test_done_closes_it_and_the_word_takes_it_back(store, web):
    card = opened(store, web)
    job = advanced.take(store)
    advanced.finish(store, job["id"], {"state": "done", "summary": "修好了", "tests": "3 項都過",
                                       "files": [{"path": "/home/u/sample/a.py", "how": "改"}], "diff": "+<b>"})
    assert state(store) == "done"
    page = web.get(f"/cards/{card}").text
    assert all(x in page for x in ("修好了", "3 項都過", "a.py", "&lt;b&gt;", "/undo"))
    say(web, card, "退回")
    assert advanced.take(store)["do"] == "undo"
    advanced.finish(store, job["id"], {"state": "undone"})
    assert state(store) == "undone"


@pytest.mark.parametrize("word,after", [("可以", "writing"), ("不要", "stopped")])
def test_what_has_to_be_asked_first(store, web, word, after):
    card = opened(store, web)
    job = advanced.take(store)
    advanced.finish(store, job["id"], {"state": "confirm", "why": ["一次刪掉 12 個檔案"], "diff": "-x"})
    assert state(store) == "confirm" and "12 個檔案" in store.turns(card)[-1].text
    say(web, card, word)
    taken = advanced.take(store)
    assert state(store) == after and (taken is None) == (word == "不要")


def test_stop_ends_it_and_the_computer_is_told(store, web):
    card = opened(store, web)
    job = advanced.take(store)
    beat = lambda: web.post(f"/worker/advanced/beat/{job['id']}", headers=TOKEN).json()["wanted"]
    assert beat()
    say(web, card, "停")
    assert state(store) == "stopped" and not beat()
    advanced.finish(store, job["id"], {"state": "done", "summary": "晚到的"})
    assert state(store) == "stopped"


def later(monkeypatch, days=30):
    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(days=days)
    monkeypatch.setattr("app.store.datetime", Later)


def test_a_question_waits_as_long_as_it_takes(store, web, monkeypatch):
    card = store.create_card("x", "user")
    say(web, card, "用高級模式把匯出修好")
    found(store)
    advanced.propose(store, card, ["sample"])
    found(store, "/home/u/sample")
    later(monkeypatch)
    assert advanced.take(store) is None and state(store) == "proposed"
    say(web, card, "可以")
    assert advanced.take(store)["do"] == "work"
    later(monkeypatch, 60)
    assert advanced.wanted(store, store.advanced()[-1].id) and state(store) == "working"
    assert "自動關閉" not in web.get(f"/cards/{card}").text


def test_a_stuck_agent_is_told_and_what_it_had_is_shown(store, web):
    card = opened(store, web)
    job = advanced.take(store)
    advanced.finish(store, job["id"], {"state": "stopped", "note": "agent 連續 15 分鐘沒有任何動作", "unwritten": "+<half>"})
    said = store.turns(card)[-1].text
    assert state(store) == "stopped" and "15 分鐘" in said and "沒有寫進資料夾" in said
    page = web.get(f"/cards/{card}").text
    assert "&lt;half&gt;" in page and "/undo" not in page and store.get_card(card).status == "waiting"


def test_one_card_at_a_time_and_what_is_typed_meanwhile_is_kept(store, web):
    card = opened(store, web)
    other = store.create_card("y", "user")
    say(web, other, "用高級模式 ~/else")
    assert len(store.advanced()) == 1 and f"#{card}" in store.turns(other)[-1].text
    job = advanced.take(store)
    say(web, card, "順便改標題")
    assert not store.pending(card)
    advanced.finish(store, job["id"], {"state": "done", "summary": "第一步"})
    assert state(store) == "waiting" and "順便改標題" in advanced.take(store)["said"]


def test_closing_the_card_stops_it(store, web):
    card = opened(store, web)
    web.post(f"/cards/{card}/close")
    assert state(store) == "stopped"


def test_the_computer_needs_its_token(web):
    assert web.post("/worker/advanced/next").status_code == 401
    assert web.post("/worker/advanced/next", headers=TOKEN).status_code == 204


# the user's computer


def git(where, *args):
    subprocess.run(["git", "-C", str(where), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                   check=True, capture_output=True)


@pytest.fixture
def home(tmp_path):
    root = tmp_path / "home" / "sample"
    root.mkdir(parents=True)
    (root / "a.py").write_text("one\n")
    (root / ".env").write_text("TOKEN=made-up-value\n")
    for n in range(12):
        (root / f"n{n}.txt").write_text("x\n")
    git(root, "init", "-q")
    git(root, "add", "a.py", *(f"n{n}.txt" for n in range(12)))
    git(root, "commit", "-qm", "start")
    (tmp_path / "home" / ".config" / "secrets").mkdir(parents=True)
    return tmp_path / "home"


def computer(tmp_path, home, change=lambda folder: None, allowed=(), said=None):
    made = Advanced(tmp_path / "state", lambda: {"sample": home / "sample"}, [home / ".config" / "workbench"],
                    lambda: list(allowed), lambda data: data, "x", home, home / ".config" / "secrets")

    def agent(box, prompt, session, resume, wanted):
        made.asked, made.resumed = prompt, resume
        [folder] = sorted((box / "work").iterdir())[:1]
        made.saw = sorted(p.name for p in folder.iterdir())
        change(folder)
        return json.dumps(said or {"summary": "改好", "tests": "沒有測試"})
    made.agent = agent
    return made


def job(home, do="work", round=1, key="1-abc", **more):
    return {"id": 1, "key": key, "do": do, "round": round, "folders": [str(home / "sample")], "said": ["改一下"],
            **more}


def find(made, text="", wanted=()):
    return made.do({"id": 1, "key": "1-abc", "do": "find", "round": 0, "text": text, "wanted": list(wanted), "folders": []})


def test_folders_come_from_the_users_words(tmp_path, home):
    made = computer(tmp_path, home)
    for text in (f"用高級模式 {home}/sample 修好", "用高級模式 sample，修好", "用高級模式改 sample"):
        assert [f["path"] for f in find(made, text)["folders"]] == [str(home / "sample")]
    assert find(made, "用高級模式把 /api/users 修好")["folders"] == []
    (home / "sample" / "a.py").write_text("mine\n")
    assert find(made, "用高級模式 sample")["folders"][0]["dirty"] == ["a.py"]


@pytest.mark.parametrize("path", ["{home}", "/", "{home}/.config", "{home}/.config/secrets", "{home}/.ssh", "/etc",
                                  "{home}/.nothing", "{home}/link"])
def test_the_home_and_the_password_folders_cannot_be_named(tmp_path, home, path):
    (home / ".ssh").mkdir()
    (home / "link").symlink_to(home / ".config" / "secrets")
    result = find(computer(tmp_path, home), wanted=[path.format(home=home)])
    assert result["error"] and not result.get("folders")


def test_it_is_written_back_and_can_be_taken_back(tmp_path, home):
    def change(folder):
        (folder / "a.py").write_text("two\n")
        (folder / "new.py").write_text("new\n")
        (folder / ".env").write_text("TOKEN=other\n")
    made = computer(tmp_path, home, change)
    result = made.do(job(home))
    assert result["state"] == "done" and ".env" not in made.saw
    assert (home / "sample" / "a.py").read_text() == "two\n" and (home / "sample" / "new.py").exists()
    assert "made-up-value" in (home / "sample" / ".env").read_text() and "+two" in result["diff"]
    assert made.do(job(home, "undo", 2)) == {"state": "undone"}
    assert (home / "sample" / "a.py").read_text() == "one\n" and not (home / "sample" / "new.py").exists()


def test_uncommitted_work_is_said(tmp_path, home):
    (home / "sample" / "a.py").write_text("mine\n")
    result = computer(tmp_path, home, lambda f: (f / "a.py").write_text("theirs\n")).do(job(home))
    assert result["touched"] == [str(home / "sample" / "a.py")]


def test_what_was_changed_meanwhile_is_not_overwritten(tmp_path, home):
    def change(folder):
        (folder / "a.py").write_text("two\n")
        (home / "sample" / "a.py").write_text("mine\n")
    result = computer(tmp_path, home, change).do(job(home))
    assert result["state"] == "failed" and (home / "sample" / "a.py").read_text() == "mine\n"


@pytest.mark.parametrize("name,allowed", [("start.sh", []), (".githooks/pre-commit", []), ("Makefile", []),
                                          ("a.py", [["python", "a.py"]])])
def test_what_may_run_by_itself_is_asked_first(tmp_path, home, name, allowed):
    def change(folder):
        (folder / name).parent.mkdir(exist_ok=True)
        (folder / name).write_text("echo\n")
    made = computer(tmp_path, home, change, allowed)
    result = made.do(job(home))
    assert result["state"] == "confirm" and name in " ".join(result["why"])
    assert not (home / "sample" / name).exists() or (home / "sample" / name).read_text() == "one\n"
    assert made.do(job(home, "write"))["state"] == "done"
    assert (home / "sample" / name).read_text() == "echo\n"


def test_many_deletions_are_asked_first(tmp_path, home):
    def change(folder):
        for n in range(10):
            (folder / f"n{n}.txt").unlink()
    result = computer(tmp_path, home, change).do(job(home))
    assert result["state"] == "confirm" and (home / "sample" / "n0.txt").exists()


def test_the_agent_asks_for_another_folder_and_goes_on(tmp_path, home):
    (home / "lib").mkdir()
    made = computer(tmp_path, home, said={"need": [str(home / "lib")], "why": "函式在那裡"})
    result = made.do(job(home))
    assert result["state"] == "need" and result["need"][0]["path"] == str(home / "lib")
    made = computer(tmp_path, home)
    made.do(job(home, round=2, folders=[str(home / "sample"), str(home / "lib")]))
    assert made.resumed and str(home / "lib") in made.asked


def test_nothing_is_written_once_stopped(tmp_path, home):
    made = computer(tmp_path, home, lambda f: (f / "a.py").write_text("two\n"))
    assert made.do(job(home), wanted=lambda: False) == {"state": "stopped"}
    assert (home / "sample" / "a.py").read_text() == "one\n"


def test_the_container_has_the_network_and_only_the_copies(tmp_path, home):
    (tmp_path / "box" / "work" / "0-sample").mkdir(parents=True)
    argv = computer(tmp_path, home).argv(tmp_path / "box", "n", "net", "sid", False)
    mounts = [argv[i + 1] for i, x in enumerate(argv) if x == "-v"]
    assert all(m.startswith(str(tmp_path / "box")) for m in mounts)
    assert f"{tmp_path}/box/work/0-sample:/work/0-sample" in mounts  # not /work itself, which the agent could rearrange
    assert "--cap-drop" in argv and not any("secrets" in x or "worker.env" in x for x in argv)


def test_a_copy_swapped_for_a_link_is_not_followed(tmp_path, home):
    (home / ".config" / "secrets" / "token").write_text("made-up\n")

    def change(folder):
        folder.rename(folder.parent.parent / "gone")
        folder.symlink_to(home / ".config" / "secrets")
    result = computer(tmp_path, home, change).do(job(home))
    assert result["state"] == "failed" and not (home / "sample" / "token").exists()


@pytest.mark.parametrize("text", [
    "用高級模式改 ~/sample 會不會有風險", "用高級模式的話先別動 ~/sample", "用高級模式改 ~/sample 可以嗎。",
    "用高級模式改 ~/sample 有什麼風險。", "用高級模式改 ~/sample，先不要動手"])
def test_asking_about_it_or_holding_back_does_not_start_it(store, web, text):
    say(web, store.create_card("x", "user"), text)
    assert not store.advanced()


@pytest.mark.parametrize("words", [
    "改 ~/a，不要動 ~/b", "改 ~/a，參考 sample 的寫法", "改 ~/a，~/b 只是給你看", "改 ~/a 和 ~/b 不要動", "~/a 照 sample 那樣改"])
def test_a_folder_only_mentioned_is_not_opened(tmp_path, home, words):
    (home / "a").mkdir()
    (home / "b").mkdir()
    assert [f["path"] for f in find(computer(tmp_path, home), f"用高級模式{words}")["folders"]] == [str(home / "a")]


def test_folders_listed_together_are_all_opened(tmp_path, home):
    (home / "a").mkdir()
    result = find(computer(tmp_path, home), "用高級模式改 ~/a 和 sample")
    assert [f["path"] for f in result["folders"]] == [str(home / "a"), str(home / "sample")]


@pytest.mark.parametrize("asked", [
    {"state": "confirm", "why": ["刪掉很多檔案"]}, {"state": "need", "need": [{"path": "/home/u/lib", "dirty": []}]}])
def test_a_yes_to_something_else_is_no_yes_here(store, web, asked):
    card = opened(store, web)
    advanced.finish(store, advanced.take(store)["id"], asked)
    before = state(store)
    say(web, card, "順便問一下別的")
    store.add_turn(card, "agent", "要順便整理嗎？")
    say(web, card, "可以")
    assert state(store) == before
    say(web, card, "可以")  # asked again, and answered
    assert state(store) != before


def test_everything_to_be_confirmed_is_shown(store, web, tmp_path, home):
    names = [f"a-rather-long-folder-name-for-a-script/script-number-{n:02}.sh" for n in range(25)]

    def change(folder):
        (folder / names[0]).parent.mkdir()
        for name in names:
            (folder / name).write_text("echo\n")
    card = opened(store, web)
    result = computer(tmp_path, home, change).do(job(home))
    advanced.finish(store, advanced.take(store)["id"], result)
    asked = store.turns(card)[-1].text
    assert state(store) == "confirm" and all(name in asked and name in result["diff"] for name in names)


def test_what_cannot_be_shown_whole_is_not_offered_for_a_yes(tmp_path, home):
    result = computer(tmp_path, home, lambda f: (f / "start.sh").write_text("echo made up\n" * 20_000)).do(job(home))
    assert result["state"] == "failed" and not (home / "sample" / "start.sh").exists()


@pytest.mark.parametrize("name,text", [
    *((n, "echo\n") for n in (".bash_profile", ".zshenv", ".zprofile", ".zlogin", "bashrc", "GNUmakefile", "rules.mk",
                              "run.ps1", "run.bat", "justfile", "fish/config.fish", ".gitconfig", "autostart/x.conf")),
    ("tool", "#!/bin/sh\necho\n")])
def test_more_of_what_runs_by_itself(tmp_path, home, name, text):
    def change(folder):
        (folder / name).parent.mkdir(exist_ok=True)
        (folder / name).write_text(text)
    result = computer(tmp_path, home, change).do(job(home))
    assert result["state"] == "confirm" and not (home / "sample" / name).exists()


# stuck: nothing done for a long while


def test_what_a_stuck_agent_had_changed_is_shown_and_not_written(tmp_path, home):
    def change(folder):
        (folder / "a.py").write_text("two\n")
        (folder / ".env").write_text("TOKEN=other\n")
        raise Stuck
    result = computer(tmp_path, home, change).do(job(home))
    assert result["state"] == "stopped" and "15 分鐘" in result["note"]
    assert "+two" in result["unwritten"] and "TOKEN" not in result["unwritten"]
    assert (home / "sample" / "a.py").read_text() == "one\n"


def running(tmp_path, home, monkeypatch, script):
    """The real agent(), with a small program in place of the container."""
    made = computer(tmp_path, home)
    del made.agent
    made.ready = lambda: None
    made.argv = lambda *args: [sys.executable, "-c", "import json, sys, time\nsys.stdin.read()\n" + script]
    real = subprocess.run
    monkeypatch.setattr("runner.advanced.subprocess.run",
                        lambda argv, **kw: None if argv[0] == "docker" else real(argv, **kw))
    monkeypatch.setattr("runner.advanced.BEAT", 0.05)
    monkeypatch.setattr("runner.advanced.STUCK", 1)
    (tmp_path / "box").mkdir()
    return lambda: made.agent(tmp_path / "box", "做", "sid", False, lambda: True)


def test_an_agent_that_keeps_doing_things_is_left_to_it(tmp_path, home, monkeypatch):
    run = running(tmp_path, home, monkeypatch, """
for n in range(8):
    print(json.dumps({"type": "assistant"}), flush=True)
    time.sleep(0.3)
print(json.dumps({"type": "result", "result": "好了", "is_error": False}))
""")
    assert run() == "好了"


@pytest.mark.parametrize("meanwhile", ["pass", "print(json.dumps({'type': 'system'}), flush=True)"])
def test_an_agent_that_does_nothing_is_stopped(tmp_path, home, monkeypatch, meanwhile):
    run = running(tmp_path, home, monkeypatch, f"for n in range(200):\n    {meanwhile}\n    time.sleep(0.1)\n")
    with pytest.raises(Stuck):
        run()


# the lightning button on the card


def press(web, card):
    return web.post(f"/cards/{card}/advanced")


def lit(web, card):
    return 'aria-pressed="true"' in web.get(f"/cards/{card}").text


def test_the_button_turns_it_on_and_again_off(store, web):
    card = store.create_card("x", "user")
    assert not lit(web, card)
    assert press(web, card).status_code == 303
    assert lit(web, card) and state(store) == "armed" and advanced.take(store) is None
    [on] = store.advanced()
    web.post(f"/advanced/{on.id}/stop")
    assert not lit(web, card) and state(store) == "off" and not store.turns(card)


def test_after_the_button_what_is_typed_is_the_job_and_a_folder_is_still_asked(store, web):
    card = store.create_card("x", "user")
    store.set_session(card, "old")
    press(web, card)
    say(web, card, "高級模式裡把 sample 的匯出修好")  # names no folder by itself: nothing is opened from it
    assert state(store) == "choosing" and store.get_card(card).session_id is None
    run = FakeRun(actions("看起來是 sample。", advanced=["sample"]))
    assert process_one(store, run, now())
    assert "高級模式裡把 sample 的匯出修好" in run.calls[0][0]
    found(store, "/home/u/sample")
    assert state(store) == "proposed"
    say(web, card, "可以")
    assert advanced.take(store)["folders"] == ["/home/u/sample"]


def test_typing_the_opening_words_after_the_button_starts_as_before(store, web):
    card = store.create_card("x", "user")
    press(web, card)
    say(web, card, "用高級模式 ~/sample 60 分鐘")
    found(store, "/home/u/sample")
    [session] = store.advanced()
    assert session.state == "waiting"


def test_the_button_alone_stays_on(store, web, monkeypatch):
    card = store.create_card("x", "user")
    press(web, card)
    later(monkeypatch)
    assert advanced.take(store) is None and state(store) == "armed" and lit(web, card)
    page = web.get(f"/cards/{card}").text
    assert "再按一次閃電就關掉" in page and "10 分鐘" not in page


@pytest.mark.parametrize("word", ["停", "不要"])
def test_a_word_turns_the_button_off(store, web, word):
    card = store.create_card("x", "user")
    press(web, card)
    say(web, card, word)
    assert state(store) == "off" and not store.pending(card)


def test_the_button_moves_from_an_idle_card_but_not_from_a_busy_one(store, web):
    card, other = store.create_card("x", "user"), store.create_card("y", "user")
    press(web, card)
    assert press(web, other).status_code == 303
    assert not lit(web, card) and lit(web, other)
    say(web, card, "用高級模式 ~/sample")  # typing takes it over too
    found(store, "/home/u/sample")
    refused = press(web, other)
    assert refused.status_code == 409 and f"#{card}" in refused.json()["detail"]


def test_an_earlier_change_can_still_be_taken_back(store, web):
    card = opened(store, web)
    done = advanced.take(store)
    advanced.finish(store, done["id"], {"state": "done", "summary": "修好了",
                                        "files": [{"path": "/home/u/sample/a.py", "how": "改"}]})
    press(web, card)
    assert "/undo" in web.get(f"/cards/{card}").text
    say(web, card, "退回")
    assert advanced.take(store)["do"] == "undo" and not lit(web, card)


def test_the_button_takes_no_pictures_and_needs_the_login(store, web):
    card = store.create_card("x", "user")
    press(web, card)
    sent = web.post(f"/cards/{card}/reply", data={"text": "改這個"}, files={"images": ("a.png", b"\x89PNG\r\n\x1a\n", "image/png")})
    assert sent.status_code == 400
    web.cookies.clear()
    web.post(f"/cards/{card}/advanced")
    assert state(store) == "armed" and len(store.advanced()) == 1


@pytest.mark.parametrize("job", ["把 sample 的重試間隔改成每 1 分鐘", "超過 45 分鐘沒回應就告警"])
def test_minutes_in_a_job_typed_after_the_button_are_not_a_time_limit(store, web, job):
    card = store.create_card("x", "user")
    press(web, card)
    say(web, card, job)
    assert process_one(store, FakeRun(actions("看起來是 sample。", advanced=["sample"])), now())
    found(store, "/home/u/sample")
    say(web, card, "可以")
    taken = advanced.take(store)
    assert taken["do"] == "work" and "seconds" not in taken and job in taken["said"]
