# Better Thermostat – Fork SaschaKrug

Dieser Fork wird über HACS als eigenes Repository installiert. Die Domain bleibt
`better_thermostat`, daher bleiben bestehende Einträge, Entitäten und
Automationen erhalten.

## Versionen

`<Upstream-Version>.<Fork-Stand>`, z. B. `2.0.1.1`, `2.0.1.2`, nach dem Merge von
Upstream 2.0.2 dann `2.0.2.1`. Eine Fork-Version ist damit immer neuer als die
Upstream-Version, auf der sie aufbaut, und älter als die nächste Upstream-Version.

Die Version steht an drei Stellen, die zusammen geändert werden:
`custom_components/better_thermostat/manifest.json`, `pyproject.toml` und der
Eintrag `better-thermostat` in `uv.lock`.

## Release

1. Änderung per Pull Request nach `master`.
2. Version erhöhen (siehe oben), committen, pushen.
3. `gh release create <version> --target master --title <version> --generate-notes`
4. In Home Assistant: HACS → Better Thermostat → Aktualisieren, danach Neustart.

## Upstream übernehmen

Der Workflow „Upstream watch“ prüft jeden Montag `KartoffelToby/better_thermostat`
und hält ein Issue offen, solange Upstream-Commits fehlen.

```bash
git fetch upstream
git checkout -b sync/upstream-<version> master
git merge upstream/master
# Konflikte lösen; die Versionsnummer auf <Upstream-Version>.1 setzen
uv sync --locked && uv run pytest tests && uv run ruff check
git push -u origin sync/upstream-<version>
```

Danach Pull Request nach `master`, mergen und ein Release erstellen.

## Änderungen gegenüber Upstream

- Optionaler Setpoint-Hold gegen rauschgetriebene TRV-Schreibvorgänge
  (`setpoint_hold`).
- Überhitzungsschutz auch im Modus „External Sensor Offset Only“.

Eigene Änderungen klein und additiv halten, dann bleiben Merge-Konflikte selten.
