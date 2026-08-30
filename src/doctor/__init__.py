"""Doctor — check documentation claims against the code they describe.

Extracts the factual claims a documentation page makes, then settles each one
against a source of truth: a symbol lookup where that is possible, and where it
is not, two independent models reading real code and observed behaviour.

The design rule the whole thing follows: **the model finds the questions, the
code answers them.** No verdict is ever produced by a model on its own.
"""

__version__ = "0.1.0"
