#!/bin/sh
set -eu
umask 077
unset CDPATH
if [ "$#" -ne 0 ]; then
    echo '样例不接收参数。 Demo takes no arguments.' >&2
    exit 2
fi
case "$0" in
    */*) cd -P "${0%/*}" ;;
esac
exec ./shiwen --isolated-demo
