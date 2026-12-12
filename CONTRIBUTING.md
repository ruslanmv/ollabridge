# Contributing to OllaBridge

Thank you for considering contributing to OllaBridge! 🎉

We welcome contributions from the community and are excited to see what you'll bring to the project.

## How to Contribute

### Trying It and Reporting Back

Installed OllaBridge? Follow [docs/TRY_IT.md](docs/TRY_IT.md) and open an **Install report** issue, whether it worked or not.

### Reporting Bugs

If you find a bug, please open an issue on GitHub with:

1. A clear, descriptive title
2. Steps to reproduce the issue
3. Expected behavior vs actual behavior
4. Your environment (OS, Python version, OllaBridge version)
5. Any relevant logs or error messages

### Suggesting Features

Feature requests are welcome! Please open an issue with:

1. A clear description of the feature
2. Why it would be useful
3. Any examples or use cases

### Pull Requests

We actively welcome pull requests:

1. **Fork the repo** and create your branch from `ultimate` (development); open the PR against `ultimate`. `master` is production and changes only through maintainer releases from `ultimate`
2. **Make your changes** and add tests if applicable
3. **Ensure tests pass** by running `pytest`
4. **Follow the code style** (we use `black` and `ruff`)
5. **Write a clear commit message** describing your changes
6. **Open a PR** with a clear description

#### Development Setup

```bash
# Clone your fork
git clone https://github.com/YOUR_USERNAME/ollabridge.git
cd ollabridge

# Install in development mode, with the same pinned versions as CI
pip install -c constraints/ci-constraints.txt -e ".[dev]"

# Run the unit tests (integration tests need a running Ollama)
pytest tests/ --ignore=tests/integration/

# Format code
black src/
ruff check src/ --fix
```

#### Verify a clean install

CI installs the built wheel into a fresh virtualenv on Python 3.10, 3.11 and
3.12 and runs the quickstart without Ollama or any account. You can run the
same check locally:

```bash
python -m pip install build && python -m build
CONSTRAINTS=constraints/ci-constraints.txt scripts/clean_install_check.sh dist/*.whl
scripts/clean_install_check.sh pypi      # the published release, as a user gets it
```

#### Updating pinned dependencies

`constraints/ci-constraints.txt` pins the versions CI tests with;
`pyproject.toml` keeps open ranges for users. To refresh the pins, resolve on
the oldest supported Python and confirm the suite on every supported version:

```bash
python3.10 -m venv /tmp/pin && /tmp/pin/bin/pip install ".[dev]"
/tmp/pin/bin/pip freeze --exclude ollabridge > /tmp/freeze.txt
# Keep the header of constraints/ci-constraints.txt, replace the pins, and
# keep the `; python_version < "3.11"` markers on backports.asyncio.runner,
# exceptiongroup and tomli. Then run the unit tests on 3.10, 3.11 and 3.12.
```

CI also runs the suite against the latest versions on Python 3.12, so an
upstream release that breaks OllaBridge shows up before the pins move.

#### Code Style

- We use **Black** for code formatting
- We use **Ruff** for linting
- Type hints are encouraged
- Docstrings should follow Google style

#### Testing

- Add tests for new features
- Ensure existing tests pass
- Aim for >80% code coverage

```bash
# Run tests with coverage
pytest --cov=ollabridge --cov-report=html
```

## Priority Areas for Contribution

We're especially interested in contributions for:

### 🔌 Provider Adapters
- LM Studio integration
- llama.cpp support
- vLLM support
- LocalAI support

### 🌐 Tunneling/Sharing
- Cloudflare Tunnel helpers
- Tailscale integration
- Better ngrok integration

### 🔄 Streaming
- Full OpenAI streaming support
- Server-sent events (SSE) implementation

### 🔒 Security
- IP allowlisting
- Request signing
- OAuth/OIDC support
- Rate limiting improvements

### 📊 Observability
- Prometheus metrics
- OpenTelemetry support
- Better logging
- Admin dashboard

### 🧪 Testing
- Integration tests
- End-to-end tests
- Performance benchmarks

## Code of Conduct

### Our Standards

- Be respectful and inclusive
- Welcome newcomers
- Accept constructive criticism gracefully
- Focus on what's best for the community

### Unacceptable Behavior

- Harassment, discrimination, or trolling
- Personal attacks or insults
- Publishing others' private information
- Other conduct inappropriate in a professional setting

## Questions?

Feel free to:

- Open an issue for questions
- Start a discussion on GitHub Discussions
- Reach out to the maintainers

## License

By contributing, you agree that your contributions will be licensed under the MIT License.

---

**Thank you for making OllaBridge better!** 🚀
