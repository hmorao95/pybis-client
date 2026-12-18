API reference
=============

Every name below is also importable from :mod:`pybis` itself
(``from pybis import BIS``).

Client (``pybis.client``)
-------------------------

.. autoclass:: pybis.client.BIS
   :members:
   :undoc-members:
   :show-inheritance:
   :exclude-members: distribution, project_url, default_base_url,
      default_timeout, rate_limit, throttle_key, rate_limits, retry_policy,
      logger, error_class, response_encoding, force_user_agent

.. autoclass:: pybis.structure.Availability

Keys and periods (``pybis.keys``, ``pybis.periods``)
----------------------------------------------------

.. autofunction:: pybis.keys.build_key

.. autofunction:: pybis.periods.parse_period

.. data:: pybis.keys.KeySpec

   What a ``key`` argument accepts: a key string such as ``M.US+GB`` (an
   empty part is a wildcard, ``+`` joins alternatives), a mapping of
   dimension ids to a code, a ``+``-joined string, a list of codes or
   ``None`` (wildcard), or ``None`` for every series of the dataflow.

Errors (``pybis.exceptions``)
-----------------------------

.. autoclass:: pybis.exceptions.BISError

.. autoclass:: pybis.exceptions.BlockedError

Constants
---------

.. data:: pybis.client.BASE_URL

   Root of the BIS statistics API, ``https://stats.bis.org/api/v1``.

.. data:: pybis.client.BULK_URL

   Folder of the Data Portal's bulk files, ``https://data.bis.org/static/bulk``.

.. data:: pybis.client.BULK_FORMATS

   The bulk file formats: ``csv_flat``, ``csv_col``, ``csv_row``,
   ``sdmx-compact-2.1``, ``sdmx-generic-2.1`` and ``sdmx_edi``.

.. data:: pybis.client.BIS_LIMIT

   The request limit every client keeps to on each host: one request a
   second. The BIS publishes no rate and reserves the right to limit IP
   access; this is a conservative choice. A client built with a faster
   ``requests_per_second`` raises ``pybis.RateLimitError``.

Helper modules
--------------

These modules hold the client's pure helpers (no HTTP); most of their
functions are private.

.. automodule:: pybis.structure

.. automodule:: pybis.frames

.. automodule:: pybis.incremental

Command line (``pybis.cli``)
----------------------------

.. autofunction:: pybis.cli.cli

.. autofunction:: pybis.cli.main
