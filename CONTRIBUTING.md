# Contributing to pursuit-maps

Thank you for your interest in contributing! 🎉

## How to Contribute

### Reporting Bugs
- Open a GitHub issue with a clear description
- Include steps to reproduce
- Mention your OS and Python version

### Pull Requests
1. Fork the repository
2. Create a feature branch: `git checkout -b feature/my-feature`
3. Make your changes
4. Test: `python3 pipeline/pipeline.py --action validate`
5. Commit: `git commit -m 'feat(pursuit-maps): add my feature'`
6. Push: `git push origin feature/my-feature`
7. Open a Pull Request

## Commit Messages

Use a lowercase conventional subject with the exact scope `pursuit-maps` (same
pattern as the `flare-hunt` repository, which uses `(flare-hunt)`):

```text
type(pursuit-maps): short lowercase summary
```

- Use lowercase for the type, scope and first word of the summary.
- Keep the summary short, imperative and without a trailing period.
- Do not skip the scope: it tells readers which project the commit belongs to.

Types used in this repository:

| Type | Meaning |
|------|---------|
| `feat` | new feature or behaviour |
| `fix` | bug fix or repair |
| `docs` | documentation only |
| `test` | tests only |
| `chore` | routine data or report updates |
| `ci` | GitHub Actions or workflow changes |
| `refactor` | code restructuring without behaviour change |
| `style` | formatting or presentation only |
| `perf` | performance improvement |

Examples:

```text
fix(pursuit-maps): repair half-shifted rows where column H already holds YN Rating
docs(pursuit-maps): explain commit message format
chore(pursuit-maps): periodic report 2026-12-26
```

## Code Style
- Python: PEP 8, type hints where possible
- All code and comments in **English**
- Use descriptive variable names

## License
By contributing, you agree that your contributions will be licensed under the MIT License.
