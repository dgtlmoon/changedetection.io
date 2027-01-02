# DEC 2026 - PUBLIC PULL-REQUESTS ARE NOW CLOSED DUE TO THE FLOOD OF LOW QUALITY LLM GENERATED REQUESTS

These requests cost a _lot_ of human brain time to compile and understand, please accept that this is _not_ a sustainable situation. 
Your badly written low quality PR that took you 2 minutes still takes a human 10-240 minutes to think about and make sure that your PR fits the architecture.

If I merge your PR - Then you disappear - that leaves me "holding the baby" for a PR that was not necessarily even a priority. 

_The whole LLM AI Pull Request and LLM "Bug hunt" report situation is unsustainable and I must protect the focus and velocity of the project at all costs._

**I have noticed that nearly all AI PR requests simply do not fit the architecture and could have been written better with less code or solved a much wider architectural problem rather than dozens of annoying small "fixes"**.


Most public PR's take away motivation and energy from other ongoing interesting and valuable work on the project.

It seems that _most_ PRs generated completely ignore the applications architecture, whilst I am grateful for your interest - it does not weigh against the personal cost of dealing with these low quality PR's

Please just write a clear and concise issue as **Feature Request** or **Bug Report**

In some cases I will accept others as valuable contributors to the project - Please contact me directly so I can add you as a contributor.

## How to

Install the development and test dependencies with `pip install -r requirements-dev.txt`.

Please be sure that all new functionality has a matching test!

Use `pytest` to validate/test, you can run the existing tests as `pytest tests/test_notification.py` for example

### New dependencies

Please check the licence before adding anything to `requirements.txt`. MIT, BSD,
Apache-2.0, LGPL and MPL are fine; GPL and AGPL are not, since they would
relicense the whole project. CI enforces this. There is usually a permissive
equivalent - ask in the PR if you're not sure.

### Translations

See the [translation guide](changedetectionio/translations/README.md) for i18n template patterns and workflow.
