.PHONY: help check install voice run lint

help:
	@echo "make install   symlink ~/.local/bin/clicky plus desktop and systemd files"
	@echo "make voice     build whisper.cpp and install piper (offline voice stack)"
	@echo "make check     report what is installed and what is missing"
	@echo "make run       run in the foreground"
	@echo "make lint      byte-compile every module"

install:
	./scripts/install.sh

voice:
	./scripts/install-voice.sh

check:
	./bin/clicky check

run:
	./bin/clicky

lint:
	python3 -m compileall -q clicky && echo "ok"
