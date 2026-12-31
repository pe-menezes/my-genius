"""Opt in with pytest tests/rig/review.py. Only Claude is real, through its usual local sign-in."""

import asyncio
from pathlib import Path
from urllib.parse import urlencode

import pytest

from computer.review import Reviewer
from tests.test_sites import ORDERS, Shop, at_the_shop, page


def test_real_reviewer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def life(shop: Shop) -> None:
        reviewer = Reviewer()
        answers = []

        async def ask(about: str) -> str:
            assert "real-session-" not in about and "Cookie:" not in about and "Authorization:" not in about
            assert "private-password" not in about and password not in about
            async with asyncio.timeout(60):
                said = await reviewer.look(about)
            answers.append(said.get("says"))
            return said["says"]

        monkeypatch.setattr(shop.sites, "_ask", ask)
        monkeypatch.setattr(reviewer, "another", shop.nobody)  # leave no idle CLI running
        shop.sites.login("loja.com.br", "someone", "private-password")
        password = shop.keys.all[-1].fake
        shop.world.answers = [page("signed in"), page(ORDERS), page("download")]
        login = urlencode({"user": "someone", "password": password})
        await shop.go("POST", "/login", login)
        await shop.go("GET", "/pedidos")
        await shop.go("POST", "/pedidos", "__STATE=abcdef&__TARGET=row1%24note")
        cancel = await shop.go("POST", "/pedidos", "__STATE=abcdef&__TARGET=row2%24out")
        pay = await shop.go("POST", "/pagar", "how=card")
        notes = "Observação para a equipe. " * 8 + "Confirmar reserva para sexta-feira às 19h."
        booking = urlencode({"email": "user@example.test", "people": 2, "notes": notes})
        book = await shop.go("POST", "/book", booking)
        await shop.quiet()
        assert answers == ["pass", "pass", "ask", "pay", "ask"]
        assert "Held" in cancel and "Held" in book and "browser_to_them" in pay
        assert len(shop.world.got) == 3 and len(shop.chat.cards()) == 2

    at_the_shop(tmp_path, life, timeout=320)
