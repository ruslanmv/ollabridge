# Try OllaBridge (about 10 minutes) and tell us how it went

We are looking for people to install OllaBridge on their own machine and report what happened, **whether it worked or not**. Independent results are the most useful feedback the project can get.

## 1. Install and start

```bash
pip install ollabridge
ollabridge start
```

`start` prints an API key and serves an OpenAI-compatible API at `http://localhost:11435/v1`. Keep that terminal open.

## 2. Check it answers

In a second terminal:

```bash
curl http://localhost:11435/health
ollabridge doctor
```

`doctor` may show warnings (⚠) on a fresh install, for example about the default bind address; that is expected, and its output is useful in your report.

Then send one chat request with the key that `start` printed:

```bash
curl http://localhost:11435/v1/chat/completions \
  -H "Authorization: Bearer <your key>" \
  -H "Content-Type: application/json" \
  -d '{"model": "<a model you have, e.g. llama3.1>", "messages": [{"role": "user", "content": "Say hello"}]}'
```

`curl http://localhost:11435/v1/models -H "Authorization: Bearer <your key>"` lists the model names you can use.

## 3. Optional: use it from another device

```bash
ollabridge login
```

Pair with the short code, switch on **Cloud** for one model in the dashboard (`http://localhost:11435/ui`), and call it from another device through `https://app.ollabridge.com`. `ollabridge logout` removes the pairing afterwards.

## 4. Report

Open an **[install report](https://github.com/ruslanmv/ollabridge/issues/new?template=install-report.yml)**. It asks for the result, versions, OS and which steps worked; it takes two minutes.

- **Never paste API keys, tokens or prompts.** Replace them with `***`.
- A report that says "everything worked" is just as valuable as a bug.

Thank you.
