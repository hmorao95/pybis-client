"""
Run the command-line interface as ``python -m pybis``.

The ``pybis-client`` console script runs the same :func:`pybis.cli.cli`.
"""

from pybis.cli import cli

if __name__ == "__main__":
    cli()
