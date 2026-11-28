# google-health-claude

A personal tool that reads my own Google Health (Fitbit) data so I can analyse it with Claude.
Used only by me. Not a public service.

A scheduled job fetches my data twice a day with read-only access into a private repository
and turns it into tables. Claude reads those tables through a local, read-only server on my
own computer. The code is public; the data is not.

- [README](https://github.com/eshkurti/google-health-claude#readme): how it works, a
  quickstart on invented demo data, privacy, tests and evaluation results
- [Design decisions](https://github.com/eshkurti/google-health-claude/tree/main/docs/adr)
- [Changelog](https://github.com/eshkurti/google-health-claude/blob/main/CHANGELOG.md)

[Privacy Policy](privacy) · [Source code](https://github.com/eshkurti/google-health-claude)
