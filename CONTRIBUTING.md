# Contributing

Thanks for your interest in contributing to Smart Drink Fridge.

All community changes go through a **pull request** to `main`, including
translations, code and documentation. Direct commits to `main` are reserved
for the maintainer. You can open a pull request without opening an issue first.

## Your first translation fix

[Pick your language](translations/README.md) to see the app in the demo and edit
the matching file on GitHub. Many translations started as AI drafts. Native
speakers can help by fixing even one word. A short pull request title is enough.
You can skip local setup, tests and screenshots for a wording change. The
[good first issues](https://github.com/DerRobin99/smart-drink-fridge/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22)
are a place to find ideas. Several people can contribute to the same translation
issue, so please leave it open when you send your PR.

## Contributor credit

Every merged community change earns a [contributor credit](CONTRIBUTORS.md).
The maintainer takes care of it. You only need to send your PR from your own
GitHub account. GitHub's private commit email works too.

When merging, keep the original author and any co-authors on their commits.
Include the contributor's public GitHub handle and a link to the merged PR
in `CONTRIBUTORS.md` with the next release. Returning contributors get a link
for each PR. Never ask for a personal email address in a public issue or PR.

## Reporting bugs

Before opening a new issue, please check if a similar issue already exists.

When reporting a bug, please include:

- What you expected to happen
- What actually happened
- Raspberry Pi or system model
- Operating system
- Docker or native installation
- Relevant logs or error messages
- Steps to reproduce the issue

Please do not include passwords, API tokens, private keys or other sensitive information.

## Feature requests

Feature ideas are welcome.

Please describe:

- What you would like to add
- Why it would be useful
- How you imagine it working

## Code pull requests

If you want to contribute code:

1. Fork the repository
2. Create a new branch for your changes
3. Make and test your changes
4. Open a pull request

Please keep pull requests focused on one change or feature where possible.

For larger changes, opening an issue first is recommended so the idea can be discussed before implementation.

## Checklist for code changes

- Keep changes focused and consider compatibility with existing installations.
- Update the relevant tests and run them before submitting the pull request.
- Check affected screens on desktop and mobile. Test Docker builds and connected
  hardware when relevant. Mention anything you couldn't test.
- Add user-facing text to the translation files. Update the README, wiki,
  roadmap and configuration examples where needed.
- Leave out credentials, tokens, databases, backups and personal data.

## License

By contributing to this project, you agree that your contributions will be licensed under the MIT License.
