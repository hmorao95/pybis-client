"""
Module entry point enabling ``python -m pybis``.

Running the package as a module delegates to :func:`pybis.core.main`, which
launches the Fire-generated command-line interface, the same as the
``pybis-client`` console script.
"""

from __future__ import annotations

from pybis.core import main

if __name__ == "__main__":
    main()
