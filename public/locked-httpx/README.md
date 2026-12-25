# Two clients, one fixed HTTPX version

This standalone reproduction never contacts an external API. Keep HTTPX at 0.28.0. In separate Python 3.12 environments, install each pair with `python -m pip install -c constraints.txt -r requirements.txt` after updating the two client versions. Run `python -m pip check` and `python -m unittest -v`.

| Anthropic | Starlette | Expected |
| --- | --- | --- |
| 0.39.0 | 0.36.3 | Both clients fail |
| 0.40.0 | 0.36.3 | ASGI client fails |
| 0.39.0 | 0.37.2 | SDK client fails |
| 0.40.0 | 0.37.2 | Both pass |

These checks cover client construction and one in-process request. They do not validate remote calls or other application behavior.
