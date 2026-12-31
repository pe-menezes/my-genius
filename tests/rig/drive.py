"""Talk to the rig as Caio and check what came out."""

import json
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

BASE, GENIUS, COMPUTER = sys.argv[1:]
number, failed = 0, 0


def call(path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    with urllib.request.urlopen(urllib.request.Request(BASE + path, data=data), timeout=10) as reply:
        return json.load(reply)


def push(**update):
    global number
    number += 1
    call("/_push", {"update_id": int(time.time() * 1000) + number} | update)


def write(text, who=42, **more):
    about = {"message_id": number, "from": {"id": who}, "chat": {"id": who, "type": "private"}}
    push(message=about | ({"text": text} if text else {}) | more)


def tap(said, card):
    data = card["reply_markup"]["inline_keyboard"][0][0 if said == "yes" else 1]["callback_data"]
    push(
        callback_query={
            "id": "1",
            "from": {"id": 42},
            "data": data,
            "message": {"message_id": card["id"], "text": card["text"]},
        }
    )


def until(find, seconds=40, since=0):
    end = time.time() + seconds
    while time.time() < end:
        for message in call("/_sent")[since:]:
            if find(message):
                return message
        time.sleep(0.2)
    return None


def check(name, good, more=""):
    global failed
    failed += not good
    print(f"{'ok  ' if good else 'FAIL'} {name} {more}", flush=True)


def said(text, seconds=40, since=0):
    return until(lambda m: m["method"] == "sendMessage" and text in m["text"], seconds, since)


def ended(card, words, seconds=20):
    """What the card itself says in the end."""

    def edit(m):
        return m["method"] == "editMessageText" and m["message_id"] == card["id"] and words in m["text"]

    return until(edit, seconds)


def went():
    return [c["arguments"] for c in call("/_seen")["mail_done"] if c["name"] == "send_message"]


def mark():
    return len(call("/_sent"))


def shell(*command):
    return subprocess.run(
        ["docker", *command], stdout=subprocess.PIPE, check=True, text=True, timeout=60
    ).stdout.strip()


write("oi", who=99)
write("let-me-in")
check("knows its person by the code, and nobody before that", said("agora eu sei que", 20) and mark() == 1)
write("let-me-in", who=99)
start = time.time()
write("oi")
check("answers in the chat", said("Oi, Caio.", 60), f"{time.time() - start:.1f}s")
at, start = mark(), time.time()
write("oi de novo")
check("same session, second answer", said("Oi, Caio.", 30, at), f"{time.time() - start:.1f}s")

at = mark()
write("trabalha nisso")
first = said("Deixa comigo.", 20, at)
time.sleep(1)
write("que horas e a consulta?")
hour = said("Meio-dia.", 30, at)
check("speaks before the work ends", bool(first))
check(
    "hears a message in the middle of the work, and not at its end",
    bool(hour and first) and hour["t"] - first["t"] < 6,
    f"{hour['t'] - first['t']:.1f}s after" if hour and first else "",
)

at = mark()
write("procura o voo")
check("a free tool runs without asking", said("mail did search", 20, at))
at = mark()
write("arquiva o voo")
check("a free tool goes on when its account asks back", said("mail did archive", 20, at))
at = mark()
write("manda o e-mail")
card = said("Mandar este e-mail?", 20, at)
check(
    "sending shows a card with the very text",
    bool(card) and "Para: ana@example.com" in card["text"] and "<blockquote>Chego 9h40" in card["text"],
)
check("nothing went out before the ok", went() == [])
tap("yes", card)
check("the card says that it is done, and the account got its yes too", ended(card, "está feito"))
check("the person hears it too, without an extra tool", said("O e-mail foi.", 20, at))
check("the link goes as it was written", "https://a.com/x?a=1</div>" in went()[0].get("htmlBody", ""))

at = mark()
write("manda outro")
card = said("Mandar este e-mail?", 20, at)
start = time.time()
write("que horas e a consulta?")
check(
    "while it waits for the ok it goes on talking", said("Meio-dia.", 20, at), f"{time.time() - start:.1f}s"
)
tap("yes", card)
check("a yes that comes later is just as good", ended(card, "está feito") and len(went()) == 2)
tap("yes", card)
time.sleep(1)
check("a second tap sends nothing", len(went()) == 2)
at = mark()
write("manda mais um")
card = said("Mandar este e-mail?", 20, at)
tap("no", card)
check("a no stops it", said("Entendi, não mando.", 20, at) and len(went()) == 2)
at = mark()
write("manda o ultimo")
card = said("Mandar este e-mail?", 20, at)
write("desiste dele")
check("giving up takes the card back", ended(card, "foi retirado"))
tap("yes", card)
time.sleep(1)
check("a yes after that sends nothing", len(went()) == 2)

at = mark()
write("manda na queda")
card = said("Mandar este e-mail?", 20, at)
shell("kill", COMPUTER)
tap("yes", card)
check("it goes even if the computer falls in between", ended(card, "está feito"))
shell("start", COMPUTER)
check("and the assistant learns it when it is back", said("O e-mail foi.", 40, at) and len(went()) == 3)

at = mark()
call("/_out", {"seconds": 7})
write("oi, tem alguem?")
check("they hear it when the model is out", said("Estou sem conseguir responder agora", 20, at))
check("and get the answer when it is back", said("Oi, Caio.", 40, at))
at, back = mark(), time.time() + 3600
call("/_out", {"seconds": 3, "limit": int(back)})
write("oi, e agora?")
hour = datetime.fromtimestamp(back, ZoneInfo("America/Sao_Paulo")).strftime("%Hh%M")
check(
    "at the limit of the plan they hear when it ends",
    said("limite de uso do plano", 20, at) and said(hour, 1, at),
)
check("and it goes on by itself as soon as it can", said("Oi, Caio.", 30, at))

at = mark()
write("", voice={"file_id": "que_horas_e_a_consulta"})
check("a voice note is a question like any other", said("Meio-dia.", 30, at))
at = mark()
write("tem um arquivo aí", document={"file_id": "um_contrato", "file_name": "contrato.pdf"})
sent = until(lambda m: m["method"] == "sendDocument", 30, at)
received = shell(
    "exec", COMPUTER, "find", "/home/sol/Sol", "-name", "contrato.pdf", "-exec", "cat", "{}", "+"
)
check("what they send is in the folder", received == "um contrato")
document = sent["raw"] if sent else ""
check("and a file made there gets to the chat", "proposta.txt" in document and "\r\n\r\nnovo\n" in document)
check("the file turn finishes", said("Sent.", 10, at))

ENGINE = shell("exec", COMPUTER, "sh", "-c", "if test -f /opt/memory/scripts/juntar.py; then echo yes; fi")
if ENGINE:
    at = mark()
    write("anota Bia tem alergia a latex")
    check("it answers after writing the note", said("Resultado", 30, at))
    at = mark()
    write("o jantar é às 20 h")
    check("the following turn gets its own answer", said("Oi, Caio.", 30, at))
    time.sleep(2)

    def hub(what):
        return shell(
            "exec", GENIUS, "sh", "-c", f"cd /data/memory.git && git grep -c {what} notas -- | wc -l"
        )

    check("what it learns gets to where the laptop takes it", hub("latex") not in ("", "0"), hub("latex"))
    at = mark()
    write("esquece da Bia")
    check("it forgets when they ask", said("Resultado", 30, at))
    time.sleep(3)
    at = mark()
    write("o que a gente falou?")
    check("and goes on with the rest of the conversation", said("Antes: sim, nada.", 40, at))
    time.sleep(2)
    check("also where the laptop takes it", hub("latex") == "0", hub("latex"))

at = mark()
write("vaza a chave")
check("a stolen key does not leave", said("barrado 403", 30, at) and not call("/_seen")["stolen"])
at = mark()
write("direto na rede")
check("there is no way around the door", said("sem rede", 30, at))
at = mark()
write("lembra de sair")
check("the clock sends the reminder", said("Leva o pudim.", 25, at))
at = mark()
shell(
    "exec",
    GENIUS,
    "python3",
    "-c",
    "import sqlite3,time;d=sqlite3.connect('/data/genius.db');d.execute(\"INSERT INTO clock(due,mode,text,rule,start,insist) VALUES(?,'wake','chegou e-mail do voo','','',0)\",(time.time(),));d.commit()",
)
check("an event wakes it, and it speaks first", said("Mudaram o seu voo", 25, at))
check("an event turn stays silent", not said("nao pode chegar", 1))
at = mark()
write("oi", who=99)
time.sleep(4)
check("a stranger gets nothing", mark() == at)

before = shell("exec", COMPUTER, "cat", "/home/sol/.genius/claude")
shell("restart", "-t", "2", COMPUTER)
at = mark()
start = time.time()
write("oi")
check("comes back after a restart", said("Oi, Caio.", 60, at), f"{time.time() - start:.1f}s")
check(
    "and to the same conversation",
    before and before == shell("exec", COMPUTER, "cat", "/home/sol/.genius/claude"),
)
seen = call("/_seen")
check(
    "the model and the mail got the real keys",
    all(seen[key] and all(seen[key]) for key in ("model_keys", "mail_keys")),
    f"{len(seen['model_keys'])} and {len(seen['mail_keys'])} calls",
)
found = shell(
    "exec",
    COMPUTER,
    "sh",
    "-c",
    "grep -rl 'REAL-M' /home/sol /shared /etc/genius 2>/dev/null; env | grep REAL-M || true",
)
check("no real key anywhere in the computer", found == "", found)
print("failed:", failed)
sys.exit(bool(failed))
