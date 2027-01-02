# Connecting an account

A fresh installation works without account connectors. Add one only when there is a task for it.
Start with a disposable account and a separate installation. Account credentials belong on the
service side. Never send them through the assistant's chat or the shared folder.

## Link a supported account

The account page is optional. It needs the [protected front and per-person socket](operations.md#optional-components).
The default Compose project publishes no web ports. Configure `page` in the service's
`/data/person.toml` with the external address, for example `https://assistant.example.test/me`.
Make sure the protected origin and front route both the page and any callback to the correct
installation. Check the identity map with a separate test identity before entering credentials.

1. Visit `/me` and choose an account. Check which operations the connector can perform without
   a card. Its `SKILL.md` explains how the assistant uses the account.
2. Finish sign-in on that page or at the provider. A token is tested with the configured HTTP
   probe or MCP tool list before the service installs it. A failed replacement should leave the
   previous link usable.
3. Check that the page lists the account. Try a read with a known answer. For a write that needs
   approval, use harmless test data and decline the first card. Verify the destination and the
   [record](../genius/page.py) at `/me/record`.
4. Disconnect on the accounts page. Verify that an earlier pending card can no longer act.
   Check the provider separately if you also intend to revoke its grant or linked device.

| Connector | Required on the service | Example of policy |
| --- | --- | --- |
| [Gmail](../connectors/gmail/connector.toml) | Google application, sign-in and access to the configured MCP and REST endpoints | A draft can be created directly. Sending waits for a decision. |
| [Calendar](../connectors/calendar/connector.toml) | Google application and access to the Calendar MCP endpoint | The calendar and its guests can change whether a card is needed. |
| [GitHub](../connectors/github/connector.toml) | A token entered on the page, tested against `GET /user` | The connector checks the repository, operation and branch. |
| [WhatsApp](../connectors/whatsapp/connector.toml) | A compatible `wacli` executable in the service and a code entered on the phone | The connector reads locally synchronized messages. It provides no send operation. |

For Google, provide a private `/data/google.toml` with top-level `client_id` and `client_secret`
strings. Register the exact redirect URI on the same origin, for example
`https://assistant.example.test/connectors/google/callback`. Review the scope in each manifest.
The repository supplies neither a Google project nor access to the remote services. The standard
service image omits `wacli`. Keep its store with the service data.

## Add a connector

**Installed connectors are trusted service code.** A Python module runs beside every credential.
A program can execute commands as the service user. Review all manifest changes too, especially
host lists, programs and probe destinations. Never install a connector from an account message.

At startup the service reads `*/connector.toml` under `GENIUS_CONNECTORS` (default `/connectors`)
and then `/data/connectors`. A connector for a program of one person belongs in the second, outside
this repository. Use a unique name and non-overlapping hosts. The first matching
connector handles a request. An exact host covers only itself. A leading dot also covers its
subdomains. Restart the test service after changing a connector.

For a small HTTP account begin with a manifest like this and a local test double.

```toml
name = "example"
hosts = ["api.example.test"]
env = "EXAMPLE_TOKEN"
writes = "deny"

[link]
way = "key"
try = "GET https://api.example.test/me"
try_field = "login"

[[http]]
method = "POST"
path = "^/messages$"
act = "ask"
```

Here the test provider returns a JSON object containing a non-empty `login`. The computer receives
a placeholder through `EXAMPLE_TOKEN`. A message waits for a card. Unlisted writes are refused.
The first matching HTTP rule wins. In the absence of a matching rule, GET, HEAD and OPTIONS pass.
Verify that they really are reads for this provider. The default for other methods is `ask` unless
`writes` says otherwise. Use `done` and `refused` when the HTTP status alone cannot establish success.

- Put instructions for working with the account in `SKILL.md`. Put card titles, labels and words
  in `words/en.toml` and `words/pt-BR.toml`. Check both languages with a new account.
- For an MCP account, set `mcp` and list the tools with local policy in `[tools]`. A denial wins.
  A fixed `ask` or `together` cannot be released by a read-only hint. A `conditional` rule can
  be released by the connector after a check. A `free` write can still face a local check.
  Other tools wait for approval unless the account has identified them as reads.
- Add `connector.py` only if the manifest cannot decide. Its asynchronous `see(tool, given, read,
  words)` inspects a copy of the arguments. Return a [Finding](../genius/rules.py) or `None`.
  A finding can add facts, hold or deny a request. Only a conditional rule can lift a hold.
  Use the supplied read function for context. A [ReadError](../genius/rules.py) has an HTTP status.
  A network error supplies no evidence that an item disappeared.
- A watcher needs an account-bound checkpoint. Commit it together with new input. Replacing the
  account must retire stale work. See [Gmail](../connectors/gmail/connector.py) and
  [the watcher loop](../genius/news.py).

Test the provider's success, refusal inside a successful HTTP reply, lost reply, a changed account,
an expired card, missing context and unexpected input. Use [connector tests](../tests/test_connectors.py),
[policy tests](../tests/test_policy.py) and [account tests](../tests/test_accounts.py) as examples.
