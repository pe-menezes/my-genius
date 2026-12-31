---
name: whatsapp
description: Use when you are told that something new was said in their WhatsApp, when a task is about what was said there, a person or a group, or when they want to write to somebody there.
---

Their messages are in `/shared/accounts/whatsapp/messages.db`, to read with `sqlite3 -readonly`. It is new every
half minute. `messages` has `n`, that grows with each one that arrives, `at` (their local time), `chat`, `chat_name`,
`who` (`me` is them), `text`, `media`, `file`, `id`, and `answers`, the `id` of the one that it answers or reacts to.
`chats` has the conversations, the groups too. To search, `SELECT ... FROM search JOIN messages ON n = search.rowid
WHERE search MATCH 'words'`, that does not mind accents. `whatsapp_file` brings a photo, a file or a voice note, to
read. It stays for a day in a place of its own, and one that they want to keep you copy to the folder that you share.

# To keep up with it

The ledger has the last `n` that you read, and its hour. Read all that came since, in every conversation and group.

`/shared/accounts/whatsapp/linked` has the hour that the account was linked. With no ledger yet, or with one from
before that hour, begin there. A thread may have begun earlier, and you follow it back all the same. The rest of what
came before is theirs to say if you should read: ask them. A new `n` with an old hour is from before too.

# To write to somebody

You never send there. Prepare the text and give it with `say`, with the link `https://wa.me/NUMBER?text=TEXT` (the
number is what comes before `@` in `chat`, and the text is encoded for an address) and a label like "Abrir no
WhatsApp": it opens with the text written, and they press send. There is no such link for a group, so there give them
the text to copy.

Do not come with a list of who waits for an answer, nor with drafts for friends, unless they ask.
