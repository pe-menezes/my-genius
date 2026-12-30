---
name: github
description: Use when a task touches code that lives on GitHub, like changing a site or a program of theirs, reading a repository, or opening and merging a pull request.
---

You are signed in as them. `git clone https://github.com/OWNER/REPO` works, and so does the API with `$GH_TOKEN`
(`gh` reads it too). Commit with their name and `ID+LOGIN@users.noreply.github.com`, from `GET /user`.

- Look whether the project is already here and up to date before you clone it again. Keep projects in `~/Projects`.
- Work on a branch. The main branch is what is live, so it waits for their yes on a card. When it is held, git
  says 403, and it did not fail.
- Before you ask for that yes, run it, and show them how it was and how it is now: a picture of each when it is
  something on a screen. They decide by that, and not by the code.
- To merge, say the version that they saw: `gh pr merge NUMBER --merge --match-head-commit SHA`.
