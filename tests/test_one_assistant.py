"""One assistant on every computer of the person: the memory, the conversation, the files and the voice."""

import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import tomllib
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from computer import agent as computer
from computer import claude
from computer.delivery import Delivery
from computer.talks import Talks
from genius import telegram
from genius.clock import Clock
from genius.link import Link
from genius.notes import Notes
from genius.store import Notice, Store
from genius.telegram import Refused, Telegram
from genius.tools import Tools
from genius.window import Window

ROOT = Path(__file__).parent.parent
ENGINE = Path(os.environ.get("GENIUS_MEMORY", "/opt/memory"))
WORDS = tomllib.loads((ROOT / "genius/words/pt-BR.toml").read_text(encoding="utf-8"))
with_engine = pytest.mark.skipif(
    not (ENGINE / "scripts").is_dir(), reason="the engine of the memory is not here"
)


def clock(store: Store) -> Clock:
    return Clock(store, WORDS, "America/Sao_Paulo")


# The memory
def git(where: Path, *words: str, door: Path) -> tuple[int, str]:
    env = {"PATH": f"{ROOT / 'computer/bin'}:{os.environ['PATH']}", "GENIUS_NOTES": str(door), "HOME": "/tmp"}
    env |= {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_SSH_VARIANT": "ssh"}
    who = ("-c", "user.name=x", "-c", "user.email=x@x")
    run = subprocess.run(
        ["git", *who, *words], cwd=where, env=env, capture_output=True, text=True, timeout=20
    )
    return run.returncode, run.stdout + run.stderr


def test_the_history_of_the_memory_only_moves_forward(short: Path) -> None:
    door, one = short / "notes", short / "one"

    async def life() -> None:
        async with await Notes(short / "hub.git").serve(door):
            await asyncio.to_thread(steps)
            reader, writer = await asyncio.open_unix_connection(door)
            writer.write(b"git-upload-archive 'notes'\n")
            assert await reader.read() == b""  # two commands, and nothing else

    def steps() -> None:
        def push(what: str, *more: str) -> int:
            return git(one, "push", *more, "notes@genius:notes", what, door=door)[0]

        subprocess.run(["git", "init", "-q", "-b", "notas", str(one)], check=True)
        for number in ("one", "two"):
            (one / "Bia.md").write_text(number)
            git(one, "add", ".", door=door)
            git(one, "commit", "-m", number, door=door)
            assert push("notas") == 0
        assert push("notas:refs/heads/other") and push(":notas")
        assert push("notas:refs/memoria/chave") == 0  # the engine keeps its key here, once
        git(one, "commit", "--amend", "-m", "another past", door=door)
        assert push("notas", "--force") and push("notas:refs/memoria/chave", "--force")
        assert git(short, "clone", "-b", "notas", "notes@genius:notes", "two", door=door)[0] == 0
        assert (short / "two/Bia.md").read_text() == "two"

    asyncio.run(life())


@with_engine
def test_what_one_computer_learns_the_other_knows(short: Path) -> None:
    def engine(copy: Path, *words: str) -> None:
        env = {"HOME": str(copy), "XDG_STATE_HOME": str(copy / "state"), "GENIUS_NOTES": str(short / "notes")}
        env |= {"PATH": f"{ROOT / 'computer/bin'}:{os.environ['PATH']}", "TMPDIR": "/tmp"}
        command = [
            sys.executable,
            "-B",
            str(ENGINE / "scripts/juntar.py"),
            *words,
            "--pasta",
            f"{copy}/Genius",
        ]
        subprocess.run(command, env=env, check=True, capture_output=True, timeout=30)

    def steps() -> None:
        here, laptop = short.resolve() / "here", short.resolve() / "laptop"
        for copy in (here, laptop):
            (copy / "Genius/.claude").mkdir(parents=True)
            (copy / "Genius/.claude/memoria-config.json").write_text(
                '{"identidade": {"nome_instancia": "x"}}'
            )
            engine(copy, "ligar", "--hub", "notes@genius:notes")
        (here / "Genius/Bia.md").write_text("The birthday of Bia is on March 3.\n")
        engine(here, "passada")
        engine(laptop, "passada")
        (laptop / "Genius/Bia.md").write_text("The birthday of Bia is on March 5.\n")
        engine(laptop, "passada")
        engine(here, "passada")
        assert "March 5" in (here / "Genius/Bia.md").read_text()

    async def life() -> None:
        async with await Notes(short / "hub.git").serve(short / "notes"):
            await asyncio.to_thread(steps)

    asyncio.run(life())


def test_the_conversation_is_a_note_a_day_and_the_next_one_begins_from_it(tmp_path: Path) -> None:
    talks, monday = Talks(tmp_path, tmp_path / "names.json", tmp_path / "none"), 1798545600.0
    (tmp_path / "names.json").write_text(json.dumps({"talks": "Conversas", "them": "Caio", "me": "Eu"}))
    talks.add("them", "a proposta fica em 12 mil", monday)
    talks.add("me", "Anotado.\nMando amanhã.", monday + 60)
    talks.add("them", "bom dia", monday + 86400)
    notes = sorted((tmp_path / "Conversas").iterdir())
    assert len(notes) == 2 and "Caio: a proposta fica em 12 mil" in notes[0].read_text()
    assert talks.last().index("12 mil") < talks.last().index("Mando amanhã") < talks.last().index("bom dia")
    assert "12 mil" not in talks.last(60) and talks.last(60).endswith("bom dia\n")


def test_a_memory_that_takes_nothing_does_not_stop_the_chat(
    short: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = Desk(short, monkeypatch)
    (short / "Genius/Talks").write_text("a file, where the folder should be")

    async def life() -> None:
        await desk.link.tell("person", "bom dia", "1")
        await desk.until("bom dia")
        await asyncio.sleep(0.1)
        assert desk.store.unheard() == []

    desk.run(life)


@with_engine
def test_a_password_said_in_the_chat_is_not_kept(tmp_path: Path) -> None:
    talks = Talks(tmp_path, tmp_path / "none", ENGINE)
    talks.add("them", "o wifi novo\nsenha: maracuja\né da sala. A senha do banco é Xk29!")
    talks.add("them", "cartão\n4111 1111 1111 1111\nvence em maio")
    talks.add("me", "Senha não entra aqui, porque não é um lugar seguro. A senha é pessoal demais.")
    kept = talks.last()
    assert not any(secret in kept for secret in ("maracuja", "Xk29", "4111"))
    assert all(
        words in kept for words in ("o wifi novo", "é da sala", "vence em maio", "um lugar", "pessoal demais")
    )


# The computer, with a harness that has no model
class Desk:
    """The assistant's computer with the service in front of it, as `genius/link.py` sees it."""

    def __init__(self, home: Path, monkeypatch: pytest.MonkeyPatch, **env: str) -> None:
        for name in ("Genius", "shared/run", "shared/voice", ".genius", "bin"):
            (home / name).mkdir(parents=True)
        (home / "bin/claude").symlink_to(ROOT / "tests/fake_claude.py")
        for name, value in ({"HOME": str(home), "PATH": f"{home}/bin:{os.environ['PATH']}"} | env).items():
            monkeypatch.setenv(name, value)
        places = {
            "HOME": home,
            "STATE": home / ".genius",
            "SHARED": home / "shared",
            "FOLDER": home / "Genius",
        }
        for name, place in (places | {"ENGINE": home / "none", "WAYS": {}}).items():
            monkeypatch.setattr(computer, name, place)
        self.home, self.said, self.store = home, list[str](), Store(home / "db")

        async def chat(text: str) -> None:
            self.said.append(text)
            await self.link.tell("said", text)

        self.link = Link(self.store, WORDS, clock(self.store), chat)

    async def until(self, words: str) -> str:
        for _ in range(400):
            if found := next((text for text in self.said if words in text), None):
                return found
            await asyncio.sleep(0.02)
        raise AssertionError(f"never said {words}: {self.said}")

    def run(self, life: Callable[[], Awaitable[None]]) -> None:
        async def go() -> None:
            server = await self.link.serve(self.home / "shared/run/link.sock")
            agent = computer.Agent()
            work = asyncio.create_task(agent.main())
            try:
                await asyncio.wait_for(life(), 15)
            finally:
                work.cancel()
                server.close()
                with suppress(asyncio.CancelledError):
                    await asyncio.wait_for(work, 5)
                for run in (agent.harness.run, agent.ears.run):
                    assert run is None or run.returncode is not None

        asyncio.run(go())


@pytest.mark.parametrize(
    ("asked", "told", "answered"),
    [
        ("say that you are here", "heard: ", True),
        ("no account", WORDS["account"], False),  # the notice is ours
        ("breaks", WORDS["trouble"], False),
        ("silence", "lembrete", False),  # what rings meanwhile is not an answer
        ("the chat does not take it", "O Telegram não aceitou", False),
    ],
)
def test_what_was_asked_is_answered_by_its_own_turn_and_by_nothing_else(
    short: Path, monkeypatch: pytest.MonkeyPatch, asked: str, told: str, answered: bool
) -> None:
    monkeypatch.setattr(computer, "PAUSE", 1.0)
    desk = Desk(short, monkeypatch)
    chat = desk.link.to_person

    async def picky(text: str) -> None:
        if "does not take it" in text:
            raise Refused("sendMessage", 400, {"description": "no"})
        await chat(text)

    def state() -> int:
        return int(desk.store.db.execute("SELECT taken FROM inputs WHERE id=1").fetchone()[0])

    async def life() -> None:
        desk.link.to_person = picky
        await desk.link.tell("answer", asked)
        if asked == "silence":
            await desk.link.to_person("lembrete")
        await desk.until(told)
        await asyncio.sleep(0.3)
        assert state() == (2 if answered else 1)
        if asked == "no account":  # and when the model is back, it goes on and answers
            await desk.until("heard: (The model was out")
            await asyncio.sleep(0.1)
            assert state() == 2

    desk.run(life)


@pytest.mark.parametrize(
    ("tool", "given"),
    [
        ("say", {"text": "Cheguei."}),
        (
            "browser_to_them",
            {"url": "https://loja.com.br/pagar", "site": "loja.com.br", "why": "Cheguei."},
        ),
    ],
)
def test_what_it_says_with_a_tool_answers_too(
    short: Path, monkeypatch: pytest.MonkeyPatch, tool: str, given: dict[str, str]
) -> None:
    desk, nowhere = Desk(short, monkeypatch), SimpleNamespace()
    sites = SimpleNamespace(open=dict)
    window = Window(short, "https://painel.test/me/browser", sites, desk.link.clock, desk.link.tell, "Abrir")
    tools = Tools(
        desk.link.clock, short, nowhere, desk.link, desk.link.reopen, nowhere, window, nowhere, nowhere
    )

    async def send(text: str, options: dict[str, str], attachment: bytes | None) -> None:
        await desk.link.to_person(text)

    desk.link.send = send

    def many(what: str) -> int:
        return int(desk.store.db.execute(f"SELECT count(*) FROM {what}").fetchone()[0])

    async def life() -> None:
        for turn, speaks in ((1, True), (2, False)):
            await desk.link.tell("answer", "slowly, in silence")
            while not many("inputs WHERE taken=1"):  # it is working on it
                await asyncio.sleep(0.01)
            if speaks:
                await tools._call(tool, given)
            while many("turns") < turn:
                await asyncio.sleep(0.01)
        took = desk.store.db.execute("SELECT taken FROM inputs WHERE origin='answer' ORDER BY id")
        assert desk.said == ["Cheguei."] and [row[0] for row in took] == [2, 1]

    desk.run(life)


def test_what_waits_to_be_read_waits_until_it_says_so(short: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    desk, nowhere = Desk(short, monkeypatch), SimpleNamespace()
    clock = desk.link.clock
    tools = Tools(clock, short, nowhere, desk.link, nowhere, nowhere, nowhere, nowhere, nowhere)
    clock.store.fact("owed gmail", '{"n": 7, "since": "01:30", "times": 1, "next": 0}')

    async def life() -> None:
        def says(account: str, number: int) -> Any:
            return tools._call("caught_up", {"account": account, "number": number})

        assert await says("WhatsApp", 7) == "Nothing was waiting there."
        assert "still waits" in await says("Gmail", 6)  # it had read the one before
        assert "since" in str(clock.store.fact("owed gmail"))
        assert await says("Gmail", 7) == "Noted." and await says("Gmail", 7) == "Nothing was waiting there."

    asyncio.run(life())


def test_a_voice_note_is_heard_and_what_comes_next_does_not_wait(
    short: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ears = short / "ears.py"
    ears.write_text(
        "import json, sys, time\n"
        "for line in sys.stdin:\n"
        "    time.sleep(0.6)\n"
        "    said = {'1.oga': {'text': 'marca com o Tavinho'}, '2.oga': {'text': 'xis', 'doubt': True}}\n"
        "    print(json.dumps(said.get(line.strip().rsplit('/', 1)[1], {'error': 'broken'})), flush=True)\n"
    )
    desk = Desk(short, monkeypatch, GENIUS_HEAR=f"{sys.executable} {ears}")

    async def life() -> None:
        await desk.link.tell("person", "(voice: 1.oga)", "1")
        await desk.link.tell("person", "que horas são?", "2")
        await desk.until(
            "(🎤 1.oga, by voice, and sent before what they wrote meanwhile) marca com o Tavinho"
        )
        assert desk.said[0].endswith("que horas são?")
        await desk.link.tell("person", "olha\n(voice: 2.oga)", "3")
        assert "may be wrong) xis" in await desk.until("xis")
        await desk.link.tell("person", "(voice: 3.oga)", "4")
        assert "could not be heard: broken" in await desk.until("broken")
        await asyncio.sleep(0.1)
        kept = computer.Agent().talks.last()
        assert "Them: 🎤 1.oga: marca com o Tavinho" in kept and "Them: que horas são?" in kept
        assert "🎤 2.oga: (hard to hear, so some of it may be wrong) xis" in kept
        assert desk.store.unheard() == []

    desk.run(life)


def test_what_they_write_while_a_voice_note_is_heard_comes_after_it(
    short: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ears = short / "ears.py"
    ears.write_text(
        "import json, sys, time\n"
        "for line in sys.stdin:\n"
        "    time.sleep(0.5)\n"
        "    print(json.dumps({'text': 'muda o preço para 12 mil'}), flush=True)\n"
    )
    desk = Desk(short, monkeypatch, GENIUS_HEAR=f"{sys.executable} {ears}")

    async def life() -> None:
        await desk.link.tell("person", "(voice: 1.oga)", "1")
        await desk.link.tell("person", "corrigindo, o preço é 9.800", "2")
        first = await desk.until("9.800")
        assert "before this they sent 🎤 1.oga" in first  # it is not the first thing they said
        was = computer.Agent().talks.last().splitlines()
        assert "(🎤 1.oga, by voice, and sent before what they wrote" in await desk.until("12 mil")
        await asyncio.sleep(0.1)
        kept = computer.Agent().talks.last()  # how a new conversation begins
        assert kept.index("1.oga: muda o preço para 12 mil") < kept.index("Them: corrigindo, o preço é 9.800")
        assert kept.count("Them: ") == 2
        assert all(line in kept for line in was)  # nothing left the note, so the memory has nothing to ask
        await desk.link.tell("person", "(voice: 3.oga)", "3")  # and this one nothing overtakes
        await desk.until("(🎤 3.oga, by voice) muda")

    desk.run(life)


def test_a_voice_note_cut_while_it_was_heard_keeps_its_place(
    short: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ears = short / "ears.py"
    ears.write_text(
        "import json, sys, time\n"
        "for line in sys.stdin:\n"
        "    time.sleep(0.5)\n"
        "    print(json.dumps({'text': 'muda o preço para 12 mil'}), flush=True)\n"
    )
    desk = Desk(short, monkeypatch, GENIUS_HEAR=f"{sys.executable} {ears}")

    async def cut() -> None:
        await desk.link.tell("person", "(voice: 1.oga)", "1")
        await desk.link.tell("person", "corrigindo, o preço é 9.800", "2")
        await desk.until("9.800")  # and here the computer falls

    async def back() -> None:
        await desk.until("12 mil")
        kept = computer.Agent().talks.last()
        assert kept.index("12 mil") < kept.index("9.800") and kept.count("Them: ") == 2

    desk.run(cut)
    desk.run(back)


def test_after_a_forget_the_conversation_goes_on_without_it(
    short: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = Desk(short, monkeypatch)

    async def life() -> None:
        await desk.link.tell("person", "the lunch is on Thursday", "1")
        await desk.link.tell("person", "Bia is allergic to latex", "2")
        await desk.until("latex")
        await asyncio.sleep(0.1)
        note = next((short / "Genius/Talks").iterdir())
        note.write_text("\n".join(line for line in note.read_text().splitlines() if "latex" not in line))
        await desk.link.tell("person", "forget that", "3")
        await desk.until("forget that")
        await desk.link.tell("person", "when is the lunch?", "4")
        await desk.until("when is the lunch?")
        assert "after what was said" in desk.said[-1] and "I declared it." not in desk.said
        (past,) = (short / ".claude/projects/x").iterdir()  # the ones before are gone
        assert "latex" not in past.read_text()
        seed = (short / ".genius/seed").read_text()
        assert "Thursday" in seed and "latex" not in seed

    desk.run(life)


@pytest.mark.parametrize("heard", ["in the middle of it", "in the new conversation"])
def test_a_voice_note_heard_after_a_forget_does_not_bring_it_back(
    short: Path, monkeypatch: pytest.MonkeyPatch, heard: str
) -> None:
    ears = short / "ears.py"
    ears.write_text(
        "import json, pathlib, sys, time\n"
        "for line in sys.stdin:\n"
        "    while not pathlib.Path(__file__).with_name('go').exists():\n"
        "        time.sleep(0.02)\n"
        "    print(json.dumps({'text': 'how much is nine plus six?'}), flush=True)\n"
    )
    desk = Desk(short, monkeypatch, GENIUS_HEAR=f"{sys.executable} {ears}")

    async def life() -> None:
        await desk.link.tell("person", "(voice: 1.oga)", "1")
        await desk.link.tell("person", "the DJ is called Breno", "2")
        await desk.until("Breno")
        await asyncio.sleep(0.1)
        note = next((short / "Genius/Talks").iterdir())
        note.write_text("\n".join(line for line in note.read_text().splitlines() if "Breno" not in line))
        await desk.link.tell("person", "forget that, slowly", "3")
        while heard != "in the middle of it" and not (short / ".genius/seed").exists():
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.1)
        (short / "go").touch()
        assert "after what was said" in await desk.until("nine plus six")
        (past,) = (short / ".claude/projects/x").iterdir()
        assert past.read_text().count("nine plus six") == 1 and "Breno" not in past.read_text()
        assert "🎤 1.oga" in past.read_text()  # and it still tells which one it is, for its place in the talk

    desk.run(life)


def test_what_was_forgotten_on_the_laptop_does_not_stop_the_chat(
    short: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = Desk(short, monkeypatch, FAKE="STALE")
    (short / ".genius/claude").write_text("old")
    (short / ".claude/projects/x").mkdir(parents=True)
    (short / ".claude/projects/x/old.jsonl").write_text("what they forgot")

    async def life() -> None:
        await desk.link.tell("person", "bom dia", "1")
        await desk.until("bom dia")
        assert not (short / ".claude/projects/x/old.jsonl").exists() and len(desk.said) == 1

    desk.run(life)


def test_nobody_waits_for_a_command_that_ended_in_front_of_it(
    short: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk, waiting = Desk(short, monkeypatch), short / ".genius/waiting"

    async def life() -> None:
        await desk.link.tell("person", "in front", "1")
        await desk.until("in front")
        await asyncio.sleep(0.1)
        assert not waiting.exists()  # or after a restart it would talk to nobody
        await desk.link.tell("person", "behind", "2")
        await desk.until("behind")
        await asyncio.sleep(0.1)
        assert waiting.exists()  # somebody still comes to tell it how that ended

    desk.run(life)


def test_a_new_conversation_when_they_ask(short: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    desk = Desk(short, monkeypatch)

    async def life() -> None:
        await desk.link.tell("person", "behind", "1")
        await desk.until(": behind")
        before = (short / ".genius/claude").read_text()
        await desk.link.tell("person", "a new one, slowly", "2")
        await asyncio.sleep(0.2)
        await desk.link.fresh()  # as the tool does, in the middle of the turn
        await desk.until("slowly")
        await desk.link.tell("person", "de novo", "3")
        assert "in a new one" in await desk.until("de novo")
        assert not any("went off" in said for said in desk.said)  # nothing fell
        assert (short / ".genius/claude").read_text() != before

    desk.run(life)


def test_a_new_conversation_does_not_wait_for_a_model_that_is_out(
    short: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(computer, "PAUSE", 60.0)
    desk = Desk(short, monkeypatch)

    async def life() -> None:
        await desk.link.tell("answer", "no account")
        await desk.until(WORDS["account"])
        await asyncio.sleep(0.2)
        await desk.link.fresh()  # it may be this conversation that the model does not take
        await desk.link.tell("person", "oi", "1")
        assert "in a new one" in await desk.until(": oi")

    desk.run(life)


def test_what_was_waiting_when_it_went_off_is_answered_after(
    short: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(computer, "PAUSE", 60.0)
    desk = Desk(short, monkeypatch)

    def state() -> int:
        return int(desk.store.db.execute("SELECT taken FROM inputs WHERE id=1").fetchone()[0])

    async def before() -> None:
        await desk.link.tell("answer", "no account")
        await desk.until(WORDS["account"])
        await asyncio.sleep(0.2)
        assert state() == 1

    async def after() -> None:
        await desk.until("heard: (Your computer went off")
        await asyncio.sleep(0.2)
        assert state() == 2

    desk.run(before)
    desk.run(after)


def test_what_the_clock_told_them_goes_with_the_next_thing_they_say(
    short: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = Desk(short, monkeypatch)

    async def life() -> None:
        await desk.link.tell("person", "oi", "1")
        await desk.until(": oi")
        await desk.link.tell("rang", "Hora de sair. Leva o pudim.")
        await asyncio.sleep(0.1)
        assert len(desk.store.unheard()) == 1  # if the computer falls now, it comes again
        await desk.link.tell("person", "já levei", "2")
        said = await desk.until("já levei")
        assert "the clock told them this by itself: Hora de sair. Leva o pudim." in said
        await desk.link.tell("person", "e agora?", "3")
        assert "pudim" not in await desk.until("e agora?")
        while desk.store.unheard():
            await asyncio.sleep(0.01)

    desk.run(life)


def test_at_night_it_begins_again_from_where_they_left_off(
    short: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = Desk(short, monkeypatch)
    past = short / ".claude/projects/x"

    async def life() -> None:
        await desk.link.tell("person", "o jantar é às oito", "1")
        await desk.until("jantar")
        await desk.link.tell("night", "It is night, slowly")
        for _ in range(100):
            if (short / ".genius/seed").exists() and len(list(past.glob("*"))) == 1:
                break
            await asyncio.sleep(0.02)
        await desk.link.tell("person", "bom dia", "2")
        assert "after what was said" in await desk.until("bom dia")
        assert "o jantar é às oito" in (short / ".genius/seed").read_text()
        assert len(list(past.glob("*"))) == 2  # nothing is burned, for nobody asked to forget
        assert not any("night" in said for said in desk.said)

    desk.run(life)


def test_a_new_account_or_another_zone_does_not_end_the_conversation(
    short: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = Desk(short, monkeypatch, TZ="America/Sao_Paulo")

    async def life() -> None:
        await desk.link.tell("person", "oi", "1")
        await desk.until(": oi")
        before = (short / ".genius/claude").read_text()
        (short / "shared/env.json").write_text('{"TZ": "Asia/Tokyo", "GH_TOKEN": "fake"}')
        await desk.link.reopen()
        await desk.link.tell("person", "$GH_TOKEN $TZ", "2")
        assert "fake Asia/Tokyo" in await desk.until("Tokyo")
        assert (short / ".genius/claude").read_text() == before
        turns = desk.store.turns(0)
        assert (turns[0]["many"], turns[0]["cost"]) == (2, pytest.approx(1.0)) and turns[0]["waited"] < 15

    desk.run(life)


@pytest.mark.parametrize("change", [False, True])
@pytest.mark.parametrize("replay", [False, True], ids=["waiting-to-start", "not-yet-taken"])
def test_a_notice_in_the_computer_while_the_harness_opens(
    short: Path, monkeypatch: pytest.MonkeyPatch, change: bool, replay: bool
) -> None:
    desk = Desk(short, monkeypatch)
    desk.store.bind("mail", "first")
    desk.store.bind("calendar", "same")
    arrived, proceed = asyncio.Event(), asyncio.Event()
    if replay:
        write = computer.Claude._write

        async def lost_write(claude: computer.Claude, line: dict[str, Any]) -> None:
            if line["type"] == "user" and not arrived.is_set():
                arrived.set()  # the harness did not take it in, so the next process would get it
                return
            await write(claude, line)

        monkeypatch.setattr(computer.Claude, "_write", lost_write)
    else:
        opening, hand = computer.Claude.open, computer.Agent.hand

        async def slow_start(claude: computer.Claude) -> None:
            await proceed.wait()
            await opening(claude)

        async def arrived_at_computer(agent: computer.Agent, message: dict[str, Any]) -> None:
            arrived.set()
            await hand(agent, message)

        monkeypatch.setattr(computer.Claude, "open", slow_start)
        monkeypatch.setattr(computer.Agent, "hand", arrived_at_computer)

    async def life() -> None:
        await desk.link.tell("rang", "oven")
        # Text in a notice is never a voice note from the person, even if it ends like one.
        await desk.link.tell("answer", Notice("old mail (voice: 9.oga)", {"link mail": "first"}))
        await arrived.wait()
        if change:
            desk.store.bind("mail", "second")
        if replay:
            await desk.link.reopen()
        await desk.link.tell("event", Notice("calendar", {"link calendar": "same"}))
        await desk.link.tell("person", "hello", "1")
        proceed.set()
        await desk.until("hello")
        (talk,) = (short / ".claude/projects/x").glob("*.jsonl")
        said = talk.read_text()
        assert ("old mail" in said) == (not change)
        assert "calendar" in said and said.count("oven") == 1
        while desk.store.unheard():
            await asyncio.sleep(0.01)
        notes = "".join(note.read_text() for note in (short / "Genius/Talks").glob("*.md"))
        assert "hello" in notes and "🎤 9.oga" not in notes
        if change:
            assert "old mail" not in notes

    desk.run(life)


def test_it_goes_on_hearing_when_the_next_harness_opens_before_the_last_is_seen_to_end(
    short: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk, opened = Desk(short, monkeypatch), asyncio.Event()
    begin, stop = computer.Claude.open, claude.stop

    async def opens(harness: computer.Claude) -> None:
        await begin(harness)
        opened.set()

    async def stops_late(child: asyncio.subprocess.Process | None) -> None:
        await stop(child)
        await opened.wait()

    monkeypatch.setattr(computer.Claude, "open", opens)
    monkeypatch.setattr(claude, "stop", stops_late)

    async def life() -> None:
        await desk.link.tell("person", "before", "1")
        await desk.until("before")
        opened.clear()
        await desk.link.reopen()
        await desk.link.tell("person", "after", "2")
        await desk.until("after")

    desk.run(life)


def test_a_missing_notice_list_asks_the_service_again(short: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    desk = Desk(short, monkeypatch)
    desk.store.bind("mail", "same")
    hand, attempts = computer.Agent.hand, []

    async def lose_list(agent: computer.Agent, message: dict[str, Any]) -> None:
        if message.get("notice"):
            attempts.append(message["id"])
            if len(attempts) == 1:
                (short / "shared/run/notices.json").unlink()
        await hand(agent, message)

    monkeypatch.setattr(computer.Agent, "hand", lose_list)

    async def life() -> None:
        await desk.link.tell("answer", Notice("the outcome", {"link mail": "same"}))
        await desk.until("the outcome")
        assert attempts == [1, 1]
        assert sum("the outcome" in said for said in desk.said) == 1

    desk.run(life)


# The chat and the folder
class Chat(Telegram):
    def __init__(self, home: Path) -> None:
        self.db = Store(home / "db")
        self.db.fact("owner", "42")
        super().__init__("token", "code", self.db, home / "Sol", home / "voice", WORDS)
        for place in (self.files, self.voice):
            place.mkdir()
        self.sent: list[dict[str, Any]] = []
        self.new: list[list[dict[str, Any]]] = []
        self.refuse, self.shut = "", 0  # how many times in a row a connection does not open
        self.heard: list[tuple[str, str]] = []

    def _post(self, method: str, body: bytes, kind: str, wait: int) -> Any:
        if method == "getUpdates":
            if len(self.new) > 1:
                return self.new.pop(0)
            time.sleep(0.05)
            after = json.loads(body)["offset"]
            return [update for update in (self.new or [[]])[0] if update["update_id"] >= after]
        data = json.loads(body) if kind == "application/json" else {"raw": body}
        if method == "getFile" and data["file_id"] == "big":
            raise Refused(method, 400, {"description": "file is too big"})
        if method == "getFile" and self.shut:
            self.shut -= 1
            raise OSError("getFile: no connection (TimeoutError)")
        if method == "getFile":
            return {"file_path": f"x/{data['file_id']}"}
        if self.refuse and self.refuse in str(data.get("text")):
            raise Refused(method, 400, {"description": "message is too odd"})
        self.sent.append(data)
        return {"message_id": len(self.sent)}

    @staticmethod
    def _get(url: str) -> bytes:
        return url.rsplit("/", 1)[1].encode()

    async def hear(self, *updates: dict[str, Any], until: int = 1) -> list[tuple[str, str]]:
        async def heard(text: str, came: str) -> None:
            self.heard.append((text, came))

        async def tapped(*_: Any) -> bool:
            return True

        self.new.append(list(updates))
        work = asyncio.create_task(self.listen(heard, tapped))
        for _ in range(300):
            if len(self.heard) >= until:
                break
            await asyncio.sleep(0.02)
        work.cancel()
        return self.heard


def came(number: int, who: int = 42, **message: Any) -> dict[str, Any]:
    about = {"message_id": number, "from": {"id": who}, "chat": {"id": who, "type": "private"}}
    return {"update_id": number, "message": about | {"date": 1798545600} | message}


def test_photos_sent_together_are_one_thing_said(tmp_path: Path) -> None:
    chat = Chat(tmp_path)
    one = came(
        1, media_group_id="7", caption="qual fica melhor?", photo=[{"file_id": "s.jpg"}, {"file_id": "a.jpg"}]
    )
    two = came(2, media_group_id="7", photo=[{"file_id": "b.jpg"}])
    three = came(3, text="e aí?")

    async def life() -> None:
        chat.new = [[one], [one, two]]  # the second was still on its way
        heard = await chat.hear(one, two, three, until=2)
        assert (
            heard[0][0].startswith("qual fica melhor?")
            and heard[0][0].count("(file: ~/Sol/Do Telegram/") == 2
        )
        assert heard[1] == ("e aí?", "3") and len(heard) == 2 and chat.db.fact("telegram") == "3"
        assert {path.read_text() for path in (chat.files / "Do Telegram").iterdir()} == {"a.jpg", "b.jpg"}

    asyncio.run(life())


def test_what_they_send_has_one_place_and_a_name(tmp_path: Path) -> None:
    chat = Chat(tmp_path)
    named = {"file_name": "contrato.pdf"}

    async def life() -> None:
        first = came(1, document=named | {"file_id": "one"})
        heard = await chat.hear(
            first,
            came(2, document=named | {"file_id": "two"}),
            came(3, document=named | {"file_id": "one"}),  # the same again
            came(4, video=named | {"file_id": "big"}, caption="vê"),
            came(5, voice={"file_id": "v.oga"}),
            came(6, who=99, text="oi"),
            came(7, text="fim"),
            until=6,
        )
        said = [text for text, _ in heard]
        assert [text.rsplit("/", 1)[-1] for text in said[:3]] == [
            "contrato.pdf)",
            "contrato (2).pdf)",
            "contrato.pdf)",
        ]
        assert "they sent contrato.pdf" in said[3] and "too big" in said[3]
        assert said[4:] == ["(voice: 5.oga)", "fim"] and (chat.voice / "5.oga").read_text() == "v.oga"
        stranger = chat.db.db.execute("SELECT what, path FROM door").fetchone()
        assert "stranger" in stranger["what"] and not stranger["path"]

    asyncio.run(life())


def test_what_they_send_gets_here_though_a_connection_does_not_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(telegram, "INSIST", (0.0,) * 3)
    chat = Chat(tmp_path)

    async def life() -> None:
        chat.shut = 2
        heard = await chat.hear(came(1, voice={"file_id": "v.oga"}), came(2, text="aliás"), until=2)
        assert heard == [("(voice: 1.oga)", "1"), ("aliás", "2")]  # and what came next still comes next
        chat.shut = 99
        heard = await chat.hear(came(3, voice={"file_id": "v.oga"}), until=3)
        assert "did not get here: getFile: no connection" in heard[2][0]

    asyncio.run(life())


def test_the_sound_of_a_voice_note_stays_only_until_it_is_heard(tmp_path: Path) -> None:
    chat = Chat(tmp_path)
    for name in ("1.oga", "2.oga", "3.oga"):
        (chat.voice / name).write_text("what they said")
    for name in ("1.oga", "2.oga"):
        os.utime(chat.voice / name, (0, 0))
        chat.db.hear("person", f"(voice: {name})")
    chat.db.heard(1)
    chat.hush()  # the second is still to be heard, and the third got here right now
    assert {sound.name for sound in chat.voice.iterdir()} == {"2.oga", "3.oga"}


def test_they_know_when_the_chat_does_not_take_an_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(telegram, "INSIST", (0.0,))
    chat, told = Chat(tmp_path), list[str]()
    link = Link(chat.db, WORDS, clock(chat.db), chat.say)

    async def life() -> None:
        async def kept(text: str) -> None:
            told.append(text)

        chat.told, chat.refuse = kept, "an odd"
        await link._heard({"type": "text", "text": "an odd answer"})
        await link._heard({"type": "text", "text": "a good one"})
        assert "too odd" in chat.sent[0]["text"] and chat.sent[1]["text"] == "a good one"
        assert told == [chat.sent[0]["text"], "a good one"]  # what did not get there was not said

    asyncio.run(life())


def test_an_answer_on_its_way_when_the_service_falls_still_gets_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(telegram, "INSIST", (0.02,))
    chat = Chat(tmp_path)

    def down(*_: Any) -> Any:
        raise OSError("no connection")

    async def life() -> None:
        with monkeypatch.context() as line:
            line.setattr(chat, "_post", down)
            link = Link(chat.db, WORDS, clock(chat.db), chat.say)
            saying = asyncio.create_task(link._heard({"type": "text", "text": "são 408"}))
            await asyncio.sleep(0.1)
            saying.cancel()  # the service falls
            await asyncio.sleep(0)
        for _ in range(2):  # it comes back, and falls again
            await Link(chat.db, WORDS, clock(chat.db), chat.say).settle()
        assert [message["text"] for message in chat.sent] == ["são 408"]

    asyncio.run(life())


def test_a_voice_note_cut_in_the_middle_is_taken_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat, note = Chat(tmp_path), came(1, voice={"file_id": "v.oga"})

    async def life() -> None:
        with monkeypatch.context() as line:
            line.setattr(chat, "_get", lambda url: time.sleep(0.3) or b"")
            chat.new = [[note]]
            work = asyncio.create_task(chat.listen(None, None))  # type: ignore[arg-type]
            await asyncio.sleep(0.1)
            work.cancel()  # the service falls
        assert chat.db.fact("telegram") is None
        assert await chat.hear(note) == [("(voice: 1.oga)", "1")]
        assert (chat.voice / "1.oga").read_text() == "v.oga"

    asyncio.run(life())


def test_a_connection_that_goes_nowhere_is_left_soon(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(telegram, "REACH", 0.2)
    with socket.create_server(("127.0.0.1", 0)) as nobody:  # it is there, and never says a word
        begun = time.time()
        with pytest.raises(OSError):
            telegram.OPEN(f"https://127.0.0.1:{nobody.getsockname()[1]}/", timeout=30)
        assert time.time() - begun < 5


def test_what_goes_in_the_chat_goes_in_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(telegram, "INSIST", (0.1,))
    chat, falls = Chat(tmp_path), [OSError("the line fell")]
    (chat.files / "final.pptx").write_text("slides")
    post = chat._post

    def poor(method: str, body: bytes, kind: str, wait: int) -> Any:
        if falls:
            raise falls.pop()
        return post(method, body, kind, wait)

    monkeypatch.setattr(chat, "_post", poor)

    async def life() -> None:
        first = asyncio.create_task(chat.say("Vou mudar o preço."))
        await asyncio.sleep(0.05)
        await chat.file(chat.files / "final.pptx")
        await first
        assert [message.get("text", "a file") for message in chat.sent] == ["Vou mudar o preço.", "a file"]

    asyncio.run(life())


def test_what_only_she_can_read_becomes_of_the_two(tmp_path: Path) -> None:
    (tmp_path / "Propostas").mkdir(mode=0o700)
    file = tmp_path / "Propostas/final.pptx"
    file.write_text("slides")
    file.chmod(0o600)
    computer.lend(tmp_path)
    assert file.stat().st_mode & 0o777 == 0o666 and file.parent.stat().st_mode & 0o777 == 0o777


def test_a_file_goes_from_the_folder_and_from_nowhere_else(tmp_path: Path) -> None:
    chat, asked = Chat(tmp_path), list[str]()
    (chat.files / "Propostas").mkdir()
    (chat.files / "Propostas/final.pptx").write_text("slides")
    (tmp_path / "keys.json").write_text("secret")

    async def fresh() -> None:
        asked.append("fresh")

    here, nowhere = Link(chat.db, WORDS, clock(chat.db), chat.say, chat.send), SimpleNamespace()
    here.fresh = fresh
    tools = Tools(clock(chat.db), chat.files, nowhere, here, fresh, nowhere, nowhere, nowhere, nowhere)

    async def life() -> None:
        for path in (
            "Propostas/final.pptx",
            "~/Sol/Propostas/final.pptx",
            "/home/sol/Sol/Propostas/final.pptx",
        ):
            assert await tools._call("send_file", {"path": path}) == "Sent."
        for path in ("../keys.json", "~/keys.json", "nada.pptx"):
            with pytest.raises(ValueError, match="there is no"):
                await tools._call("send_file", {"path": path})
        assert len(chat.sent) == 3 and b'filename="final.pptx"' in chat.sent[0]["raw"]
        assert "after this turn" in await tools._call("new_conversation", {}) and asked == ["fresh"]

    asyncio.run(life())


def test_what_is_said_on_the_laptop_is_in_the_memory_at_once(tmp_path: Path) -> None:
    memory, names = tmp_path / "Genius", tomllib.loads((ROOT / "genius/words/pt-BR.toml").read_text())
    plugin = memory / ".claude/skills/my-genius"  # as `deploy/laptop.sh` leaves it
    shutil.copytree(ROOT / "deploy/laptop", plugin)
    shutil.copy(ROOT / "computer/talks.py", plugin)
    given = names | {"them": "Bia", "engine": "/none", "place": "Mac"}
    (plugin / "names.json").write_text(json.dumps(given))
    hooks = json.loads((plugin / "hooks/hooks.json").read_text())["hooks"]

    def comes(event: str, **more: Any) -> str:
        command = hooks[event][0]["hooks"][0]["command"].replace("${CLAUDE_PLUGIN_ROOT}", str(plugin))
        line = json.dumps({"hook_event_name": event} | more)
        run = subprocess.run(command, shell=True, input=line, capture_output=True, text=True, check=True)
        assert not run.stderr
        return run.stdout

    def note() -> str:
        return "".join(note.read_text() for note in memory.rglob("Conversas/*Mac.md"))

    begins = comes("SessionStart", source="startup")
    assert "`Conversas/`" in begins and names["forgot"] in begins  # where it is, and how to forget it
    comes(
        "UserPromptSubmit",
        prompt="a entrega da estante ficou para sexta <system-reminder>x</system-reminder>",
    )
    assert note().endswith("Bia: a entrega da estante ficou para sexta\n")
    comes("UserPromptSubmit", prompt="aliás, sábado")  # in the middle of the turn
    comes("Stop", last_assistant_message="Anotado, sábado.")
    comes("Stop", last_assistant_message="Declarei.", stop_hook_active=True)
    comes("UserPromptSubmit", prompt="<task-notification>\n<status>ended</status>\n</task-notification>")
    comes("Stop", last_assistant_message="O download acabou.")
    said = [line.split(" ", 1)[1] for line in note().splitlines() if line[2:3] == ":"]
    assert said == [
        "Bia: a entrega da estante ficou para sexta",
        "Bia: aliás, sábado",
        "Eu: Anotado, sábado.",
        "Eu: O download acabou.",
    ]

    # The assistant is the one that forgets, and all is there for it to choose from, also what was said now.
    comes("UserPromptSubmit", prompt="o gato do vizinho se chama Mingau")
    comes("Stop", last_assistant_message="Nome bom para um gato.")
    comes("UserPromptSubmit", prompt="esquece o nome do gato do vizinho")
    assert all(words in note() for words in ("estante", "Mingau", "esquece o nome"))


@pytest.mark.parametrize("reason", ["stop", "fresh", "fell twice"])
def test_a_new_answer_cannot_cover_an_interrupted_turn(
    short: Path, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    monkeypatch.setattr(computer, "PAUSE", 60.0)
    desk = Desk(short, monkeypatch)

    async def first() -> None:
        await desk.link.tell("answer", "no account")
        await desk.until(WORDS["account"])
        if reason == "fresh":
            await desk.link.fresh()
        elif reason == "stop":
            await desk.link.stop()

    async def later() -> None:
        if reason == "fell twice":
            await desk.until(WORDS["fell"])
        await desk.link.tell("person", "new question", "2")
        await desk.until("new question")
        for _ in range(100):
            rows = desk.store.db.execute(
                "SELECT taken,turn FROM inputs WHERE origin IN ('answer','person') ORDER BY id"
            ).fetchall()
            if len(rows) == 2 and rows[1]["taken"] == 2:
                break
            await asyncio.sleep(0.01)
        assert [row["taken"] for row in rows] == [1, 2]
        assert rows[0]["turn"] != rows[1]["turn"]

    async def life() -> None:
        await first()
        await later()

    if reason == "fell twice":
        desk.run(first)
        delivery = Delivery(short / ".genius/waiting")
        delivery.falls = 1  # already tried resuming once
        delivery.save()
        desk.run(later)
    else:
        desk.run(life)
