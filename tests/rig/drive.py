"""Talk to the rig as Caio and check what came out."""

import json
import subprocess
import sys
import time
import urllib.request

BASE, number, failed = "http://127.0.0.1:19000", 0, 0


def call(path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    with urllib.request.urlopen(urllib.request.Request(BASE + path, data=data), timeout=10) as reply:
        return json.load(reply)


def push(**update):
    global number
    number += 1
    call("/_push", {"update_id": int(time.time() * 1000) + number} | update)


def write(text, who=42):
    push(
        message={
            "message_id": number,
            "from": {"id": who},
            "chat": {"id": who, "type": "private"},
            "text": text,
        }
    )


def tap(said, card):
    data = card["reply_markup"]["inline_keyboard"][0][0 if said == "yes" else 1]["callback_data"]
    push(
        callback_query={
            "id": "1",
            "from": {"id": 42},
            "data": data,
            "message": {"message_id": 1, "text": card["text"]},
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


def mark():
    return len(call("/_sent"))


def shell(*command):
    return subprocess.run(["docker", *command], capture_output=True, text=True, timeout=60).stdout.strip()


write("oi", who=99)
write("let-me-in")
check("knows its person by the code, and nobody before that", said("agora eu sei que", 20) and mark() == 1)
write("let-me-in", who=99)
start = time.time()
write("oi")
check("answers in the chat", said("Oi, Caio.", 60), f"{time.time() - start:.1f}s")
start = time.time()
write("oi de novo")
check("same session, second answer", said("Oi, Caio.", 30, 1), f"{time.time() - start:.1f}s")

at = mark()
write("trabalha nisso")
first = said("Deixa comigo.", 20, at)
time.sleep(1)
write("que horas e a consulta?")
hour = said("Meio-dia.", 30, at)
check("speaks before the work ends", bool(first))
check(
    "hears a message in the middle of the work",
    bool(hour),
    f"{hour['t'] - first['t']:.1f}s after" if hour and first else "",
)

at = mark()
write("procura o voo")
check("a free tool runs without asking", said("mail did search", 20, at))
at = mark()
write("manda o e-mail")
card = said("Mandar este e-mail?", 20, at)
check(
    "sending shows a card with the very text",
    bool(card) and "to: ana@example.com" in card["text"] and "Chego 9h40." in card["text"],
)
check(
    "nothing went out before the ok",
    [c["name"] for c in call("/_seen")["mail_calls"]].count("send_message") == 0,
)
tap("yes", card)
check("a quick yes goes on by itself", said("mail did send_message", 20, at))

at = mark()
write("manda outro")
card = said("Mandar este e-mail?", 20, at)
check("a slow yes frees the conversation", said("Held as request", 25, at))
tap("yes", card)
time.sleep(4)
sent = [c["name"] for c in call("/_seen")["mail_calls"]].count("send_message")
check("the door sends it by itself after the yes", sent == 2, f"{sent} sent")
tap("yes", card)
time.sleep(2)
sent = [c["name"] for c in call("/_seen")["mail_calls"]].count("send_message")
check("a second tap sends nothing", sent == 2)
check("an event turn stays silent", not said("nao pode chegar", 1, at))
at = mark()
write("manda mais um")
card = said("Mandar este e-mail?", 20, at)
tap("no", card)
check("a no stops it", said("said no", 20, at))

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
    "mg-genius",
    "python3",
    "-c",
    "import sqlite3,time;d=sqlite3.connect('/data/genius.db');d.execute(\"INSERT INTO alarms(due,mode,text) VALUES(?,'wake','chegou e-mail do voo')\",(time.time(),));d.commit()",
)
check("an event wakes it, and it speaks first", said("Mudaram o seu voo", 25, at))
at = mark()
write("oi", who=99)
time.sleep(4)
check("a stranger gets nothing", mark() == at)

before = shell("exec", "mg-computer", "cat", "/home/sol/.genius/claude")
shell("restart", "-t", "2", "mg-computer")
at = mark()
start = time.time()
write("oi")
check("comes back after a restart", said("Oi, Caio.", 60, at), f"{time.time() - start:.1f}s")
check(
    "and to the same conversation",
    before and before == shell("exec", "mg-computer", "cat", "/home/sol/.genius/claude"),
)
seen = call("/_seen")
check(
    "the model and the mail got the real keys",
    all(seen["model_keys"]) and all(seen["mail_keys"]),
    f"{len(seen['model_keys'])} and {len(seen['mail_keys'])} calls",
)
found = shell(
    "exec",
    "mg-computer",
    "sh",
    "-c",
    "grep -rl 'REAL-M' /home/sol /shared /etc/genius 2>/dev/null; env | grep REAL-M",
)
check("no real key anywhere in the computer", found == "", found)
print("failed:", failed)
sys.exit(bool(failed))
