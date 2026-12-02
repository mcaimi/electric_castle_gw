"""Admin operations shared by the admin API and the CLI.

Functions take an ``AsyncSession`` and raise ``GatewayError``; they commit their own changes.
"""
