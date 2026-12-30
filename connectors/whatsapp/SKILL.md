---
name: whatsapp
description: Use when a task is about what was said in their WhatsApp, a person or a group there, or when they want to write to somebody there.
---

Their messages are in `/shared/accounts/whatsapp/messages.db`, to read with `sqlite3 -readonly`. It is new every
half minute. `messages` has `at` (their local time), `chat`, `chat_name`, `who` (`me` is them), `text`, `media`,
`file` and `id`, and `chats` has the conversations. To search, `SELECT ... FROM search JOIN messages ON n =
search.rowid WHERE search MATCH 'words'`, that does not mind accents. `whatsapp_file` brings a photo, a file or a
voice note.

You never send there. To write to a person, prepare the text and give it with `say`, with the link
`https://wa.me/NUMBER?text=TEXT` (the number is what comes before `@` in `chat`, and the text is encoded for an
address) and a label like "Abrir no WhatsApp": it opens with the text written, and they press send. There is no
such link for a group, so there give them the text to copy.

Do not come with a list of who waits for an answer, nor with drafts for friends, unless they ask.
