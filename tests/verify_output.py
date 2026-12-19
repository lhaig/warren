"""Shared conary verify output for the ld.so.conf tests: the shipped file and
the Mod/---> pair that verify prints for a modified /etc/ld.so.conf."""

SHIPPED_LD = "include ld.so.conf.d/*.conf\n"
LD_SO_CONF_MOD = (
    "   Mod -rw-r--r--    1 root  root  26 2026-03-31 15:27:12 UTC "
    "/etc/ld.so.conf\n   --->  -rw-r--r--    1 root  root  38 "
    "2026-03-31 15:27:12 UTC\n")
