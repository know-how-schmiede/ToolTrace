# ToolTrace Makefile
#
# Ziele:
#   make install   Virtuelle Umgebung anlegen, Abhaengigkeiten installieren,
#                  .env anlegen und Datenbank migrieren
#   make start     Anwendung im Hintergrund starten
#   make stop      Anwendung stoppen
#   make restart   Anwendung neu starten
#   make status    Status der laufenden Anwendung anzeigen
#   make logs      Log der Anwendung anzeigen
#   make test      Tests ausfuehren
#   make clean     PID-Datei/Log entfernen (Daten bleiben erhalten)

SHELL := /bin/bash
.DEFAULT_GOAL := help

PYTHON ?= python3
VENV_DIR ?= .venv
VENV_PYTHON := $(VENV_DIR)/bin/python
VENV_PIP := $(VENV_DIR)/bin/pip
FLASK := $(VENV_DIR)/bin/flask
DEPS_STAMP := $(VENV_DIR)/.deps-stamp

APP_HOST ?= 127.0.0.1
APP_PORT ?= 5000
PID_FILE := instance/tooltrace.pid
LOG_FILE := instance/tooltrace.log

.PHONY: help install start stop restart status logs test clean

help:
	@echo "Verfuegbare Ziele:"
	@echo "  make install   Abhaengigkeiten installieren, .env anlegen, DB migrieren"
	@echo "  make start     ToolTrace im Hintergrund starten (http://$(APP_HOST):$(APP_PORT))"
	@echo "  make stop      ToolTrace stoppen"
	@echo "  make restart   ToolTrace stoppen und neu starten"
	@echo "  make status    Anzeigen, ob ToolTrace laeuft"
	@echo "  make logs      Anwendungslog anzeigen"
	@echo "  make test      Testsuite ausfuehren"
	@echo "  make clean     Log und verwaiste PID-Datei entfernen"

install: $(VENV_DIR)/bin/python $(DEPS_STAMP) .env
	@mkdir -p instance storage
	@"$(FLASK)" --app run.py db upgrade
	@echo "Installation abgeschlossen. Start mit: make start"

# Virtuelle Umgebung anlegen
$(VENV_DIR)/bin/python:
	@$(PYTHON) -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' \
		|| { echo "Fehler: Python 3.11 oder neuer wird benoetigt."; exit 1; }
	$(PYTHON) -m venv "$(VENV_DIR)"

# Abhaengigkeiten nur bei Aenderung an requirements.txt neu installieren
$(DEPS_STAMP): requirements.txt $(VENV_DIR)/bin/python
	@"$(VENV_PIP)" install --upgrade pip
	@"$(VENV_PIP)" install -r requirements.txt
	@touch "$(DEPS_STAMP)"

# Konfigurationsdatei aus Vorlage anlegen (bestehende .env bleibt erhalten)
.env:
	@cp .env.example .env
	@echo ".env aus .env.example erstellt. Bitte ggf. SECRET_KEY anpassen."

start: install
	@mkdir -p instance
	@if [ -f "$(PID_FILE)" ] && kill -0 "$$(cat "$(PID_FILE)")" 2>/dev/null; then \
		echo "ToolTrace laeuft bereits (PID $$(cat "$(PID_FILE)"))."; \
	else \
		rm -f "$(PID_FILE)"; \
		nohup "$(FLASK)" --app run.py run --host "$(APP_HOST)" --port "$(APP_PORT)" \
			> "$(LOG_FILE)" 2>&1 < /dev/null & \
		PID=$$!; \
		echo $$PID > "$(PID_FILE)"; \
		sleep 1; \
		if kill -0 $$PID 2>/dev/null; then \
			echo "ToolTrace gestartet (PID $$PID): http://$(APP_HOST):$(APP_PORT)"; \
		else \
			rm -f "$(PID_FILE)"; \
			echo "Fehler beim Starten von ToolTrace. Log:"; \
			cat "$(LOG_FILE)"; \
			exit 1; \
		fi; \
	fi

stop:
	@if [ ! -f "$(PID_FILE)" ]; then \
		echo "ToolTrace laeuft nicht (keine PID-Datei)."; \
	else \
		PID=$$(cat "$(PID_FILE)"); \
		if kill -0 $$PID 2>/dev/null; then \
			kill $$PID; \
			for i in $$(seq 1 20); do \
				kill -0 $$PID 2>/dev/null || break; \
				sleep 0.25; \
			done; \
			if kill -0 $$PID 2>/dev/null; then \
				kill -9 $$PID; \
			fi; \
			echo "ToolTrace gestoppt (PID $$PID)."; \
		else \
			echo "Prozess $$PID laeuft nicht mehr; verwaiste PID-Datei entfernt."; \
		fi; \
		rm -f "$(PID_FILE)"; \
	fi

restart: stop start

status:
	@if [ -f "$(PID_FILE)" ] && kill -0 "$$(cat "$(PID_FILE)")" 2>/dev/null; then \
		echo "ToolTrace laeuft (PID $$(cat "$(PID_FILE)")): http://$(APP_HOST):$(APP_PORT)"; \
	else \
		echo "ToolTrace laeuft nicht."; \
	fi

logs:
	@if [ -f "$(LOG_FILE)" ]; then cat "$(LOG_FILE)"; else echo "Kein Log vorhanden."; fi

test: install
	"$(VENV_PYTHON)" -m pytest

clean:
	@rm -f "$(PID_FILE)" "$(LOG_FILE)"
	@echo "Log und PID-Datei entfernt."
