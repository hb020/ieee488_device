"""Shared outcome exceptions for VISA and raw-RPC tests."""


class IncompleteTest(Exception):
    """The test ran, but available observations cannot establish a verdict."""
