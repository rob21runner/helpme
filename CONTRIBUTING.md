# Contributing to Help Me.

Thank you for your interest! To report a problem or suggest an idea, open an
[issue](https://github.com/rob21runner/helpme/issues).

This repository receives one commit per version. An accepted contribution is therefore included in the next version rather
than merged as is.

## Contribution agreement

Help Me is for noncommercial use only ([license](LICENSE.md)), except for its author, who may use it commercially. By
opening a pull request, you accept the following agreement:

> I am the author of this contribution, or I have the right to submit it. I grant the Help Me rights holder a worldwide,
> perpetual, royalty-free, irrevocable and non-exclusive license to use, reproduce, modify, distribute and sublicense this
> contribution, including for commercial purposes and under other licenses. I keep the copyright on my contribution.

## In practice

- The displayed texts are in French in the code, and translated in `server/app/web/assets/i18n/` and `agent/ui/i18n/`.
  `python tools/i18n_keys.py` lists what is missing.
- Before you submit: `uv run pytest` in `server/`, and `cargo test --lib` in `agent/src-tauri/`.
