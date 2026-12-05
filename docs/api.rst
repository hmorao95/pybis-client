API reference
=============

Client
------

.. autoclass:: pybis.BIS
   :members:
   :undoc-members:
   :show-inheritance:

.. autoclass:: pybis.Availability

Keys and periods
----------------

.. autofunction:: pybis.build_key

.. autofunction:: pybis.parse_period

.. data:: pybis.KeySpec

   What a ``key`` argument accepts: a key string such as ``M.US+GB`` (an
   empty part is a wildcard, ``+`` joins alternatives), a mapping of
   dimension ids to a code, a ``+``-joined string, a list of codes or
   ``None`` (wildcard), or ``None`` for every series of the dataflow.

Errors
------

.. autoclass:: pybis.BISError

.. autoclass:: pybis.BlockedError

Constants
---------

.. data:: pybis.BASE_URL

   Root of the BIS statistics API, ``https://stats.bis.org/api/v1``.

.. data:: pybis.BULK_URL

   Folder of the Data Portal's bulk files, ``https://data.bis.org/static/bulk``.

.. data:: pybis.BULK_FORMATS

   The bulk file formats: ``csv_flat``, ``csv_col``, ``csv_row``,
   ``sdmx-compact-2.1``, ``sdmx-generic-2.1`` and ``sdmx_edi``.

.. data:: pybis.BIS_LIMIT

   The request limit every client keeps to on each host: one request a
   second. The BIS publishes no rate and reserves the right to limit IP
   access; this is a conservative choice. A client built with a faster
   ``requests_per_second`` raises ``pybis.RateLimitError``.

Command line
------------

.. autofunction:: pybis.main
