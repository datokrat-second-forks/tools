# Builds the thrash watchdog. `lowprio run` starts it automatically once it
# exists; install.sh runs this for you.
CC     ?= cc
CFLAGS ?= -O2 -Wall -Wextra

lowprio-watch: watch.c
	$(CC) $(CFLAGS) -static -o $@ $<

test: lowprio-watch
	python3 test_lowprio.py

clean:
	rm -f lowprio-watch

.PHONY: test clean
