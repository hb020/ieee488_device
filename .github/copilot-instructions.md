# Copilot instructions

## Conversation language used
  British English

## Coding guidelines

- Prefer clarity and maintainability over clever or overly concise code.
- Strive for consistency with existing code patterns and conventions within the project.
- Document any deviations from established patterns and conventions.
- Add focused tests for behaviour introduced or fixed by a change; documentation-only changes do not need tests unless documentation tests exist.
- Only make decisions when there is a clear and justified reason to do so, and document the rationale behind them. Ignore low confidence suggestions from tools or external sources unless verified.

## Linting and testing

- Python changes must pass `ruff check .` and `ruff format --check .`. These checks are mandatory before commits; the repository pre-commit hook enforces them.
- Use `# noqa: RULE` only when a rule conflicts with deliberate behaviour, and briefly explain the reason.
- Run the unit tests with `python -m unittest discover -s tests/unit` from the repository root.

## Comment guidelines

- Comment the reasoning behind non-obvious design decisions and implementation choices.
- Comment all public functions, classes, and modules with docstrings explaining their purpose, parameters, return values, and any exceptions raised.
- Use type hints for function parameters and return values to improve code readability and facilitate static analysis.
- In the comments, when applicable, note the references to the relevant rules, recommendations, permissions and observations, as defined in the reference documents.
- Remove or adapt existing comments only if there is a high confidence that they are untrue or redundant.
- Be concise and avoid unnecessary verbosity in the comments.
- Ensure comments add value and clarify the intent, rather than restating the obvious.

## Reference documents

- Unless provided in `docs/`, only use the following documents as standards references:
  - IEEE 488 specification: these documents are provided in `docs/` within the project.
  - VXI-11 specification: these documents are provided in `docs/` within the project.
  - VISA specification: https://www.ivifoundation.org/downloads/VISA/vpp43_2024-01-04.pdf
  - HiSLIP specification: https://www.ivifoundation.org/downloads/Protocol%20Specifications/IVI-6.1_HiSLIP-2.0-2020-04-23.pdf
  - Do not use other documents or comments as authoritative standards references.

## `visatest` guidelines

- For all tests that cannot be completed due to missing or incomplete instrument states, or missing device functionality, mark them as incomplete using the `IncompleteTest` exception.
- Ensure that the `IncompleteTest` exception is raised with a concise message stating what can be done to complete the test, or a descriptive message indicating the reason for the incompleteness, as appropriate.
- Wherever the test completeness cannot be determined, propose solutions or steps to resolve the uncertainty.
- The goal of the `visatest` framework with the ieee488_device project is to allow fully automated and reliable testing of instrument and gateway behavior, requiring as little manual intervention as possible while clearly indicating incomplete or uncertain test conditions. The use of external tools like sigrok-cli and tshark is encouraged to facilitate accurate and comprehensive test coverage.

## Ask and plan

- Use Ask mode, or ask a focused question, when requirements leave a meaningful
  design or behavior choice unresolved; don't silently choose between
  materially different approaches.
- Use Plan mode for multi-file or otherwise substantial changes: outline the
  implementation steps before editing, then carry out the plan unless the user
  asks only for a plan.