> **Historical archive (`gtc-web`):** These Spanish probe notes document the local Phase 6 rehearsal run inside `gtc-web`. They reference legacy `gtc-web` settings (`config.settings.ci`/`test`) and are not runnable directly in standalone Playtest Lab. See [contracts/playtests/evidence/README.md](../README.md) and [docs/operations.md](../../../../docs/operations.md).

# E6 — evidencia local de operación

Cierre: [validation-results.json](validation-results.json). Datos exclusivamente sintéticos, PostgreSQL 18.6, Django 5.2.15, Godot 4.7.2 y Chromium local. El [archivo histórico del módulo](../../../../docs/history/playtests-phases-e2-e7.md#operación-y-retención--e6) describe el uso operativo de esa fase y el cierre E6 (documentación interna original de `gtc-web`) resume su alcance y riesgos.

Estos scripts crean o eliminan **solo fixtures desechables**. No son comandos de producción. Nunca reutilizar `db.sqlite3`, cuentas reales o credenciales de proveedores. Los guardas exigen `config.settings.ci`, `PLAYTESTS_LOCAL_PROBE=1`, base `e6`/`e6_*` y host local conocido. El cliente HTTP admite únicamente `http://127.0.0.1`. Los identificadores fijos de la sonda Web son públicos y sintéticos; la cookie se genera fuera del repositorio y debe destruirse al terminar.

## Repetición

1. Crear PostgreSQL temporal sin volumen persistente, base `e6`, y ejecutar migraciones con `config.settings.ci`. Usar el mismo `DJANGO_SECRET_KEY` sintético en seed y contenedor para la sesión firmada; no reutilizar secretos reales. Configurar el entorno mediante variables y no incluir sus valores en logs o documentación.
2. Ejecutar `seed_probe.py --output /tmp/e6-fixture.json` desde la raíz Django con `PYTHONPATH=.`. Arrancar la imagen local con Gunicorn, recepción habilitada solo en ese servicio desechable y origen `https://127.0.0.1:58485`. La sonda establece heartbeats como precondición de fixtures; esto no valida un scheduler real.
3. Ejecutar `seed_probe.py --edge --output /tmp/e6-fixture.json` para preparar 499.968 eventos válidos directamente en otra configuración sintética. Terminar esa carga antes de medir HTTP. No ejecutar seed y benchmark simultáneamente ni sobrescribir el fixture mientras una sonda lo usa.
4. Ejecutar `load_probe.py --base-url http://127.0.0.1:58483 --fixture /tmp/e6-fixture.json --phase normal --output /tmp/e6-normal.json`. Mide nueve clientes durante tres oleadas, junto con páginas críticas. Comprueba status y prohíbe redirecciones; una redirección al login no cuenta como revisión exitosa.
5. Ejecutar la misma sonda con `--phase edge` una sola vez: agrega 32 eventos, llena el techo de 500.000 y comprueba 429. No repetir ese append con otro contenido/IDs sobre sus secuencias ya ocupadas. `--phase review` permite medir solo los tres GET autenticados, por ejemplo después de reconstruir la imagen.
6. Ejecutar el ensayo Web documentado en la guía del adaptador del juego (repositorio externo del juego) con copia temporal del proyecto, TLS de test y puertos 58484/58485. Cerrar otros emisores antes de medir carga; `web-clock.json` conserva el resultado. No modificar la configuración de producción para usar la sonda.
7. Ejecutar `audit_probe.py --fixture /tmp/e6-fixture.json --output /tmp/e6-audit.json` con el mismo entorno CI. Contrasta nueve partidas/864 eventos del último ensayo normal y 25/500.000 del borde, reconcilia presupuestos sin aplicar y comprueba cero DML de `playtest_status` y de la purga predeterminada. El snapshot global incluye otros ensayos SDK/carga sintéticos anteriores y refleja el flag del proceso que lo consulta.
8. **Después** de la auditoría/mediciones, `purge_capacity_probe.py --fixture /tmp/e6-fixture.json --output /tmp/e6-purge.json` vence y revoca únicamente el proyecto sintético `e6-quota`. Comprueba purga parcial/reanudada de 500.000 eventos y presupuesto exacto. Este fixture deja de servir para repetir consultas al límite.
9. Para recuperación crear dos bases separadas `e6_backup_source` y `e6_restored`. Migrar la primera y ejecutar `restore_probe.py --phase seed --fixture /tmp/e6-backup.json` con recepción apagada. Hacer `pg_dump -Fc --no-owner --no-acl`, restaurarlo con `pg_restore --exit-on-error --no-owner --no-acl` en la segunda y ejecutar allí `restore_probe.py --phase verify --fixture /tmp/e6-backup.json --output /tmp/e6-restore.json`. No reabrir recepción. Registrar digest/tamaño, borrar después el dump y manifest temporal.
10. Correr las suites Django con `config.settings.ci`/base desechable y Godot con su runner existente. Retirar únicamente contenedores/red/procesos propios y archivos de cookie, TLS y dump. No borrar volúmenes personales. Comprobar el hash de SQLite personal antes/después.

Ejemplo de invocación desde la raíz Django, con las variables del entorno desechable ya configuradas:

```sh
PYTHONPATH=. python contracts/playtests/evidence/phase-6/seed_probe.py --output /tmp/e6-fixture.json
python contracts/playtests/evidence/phase-6/load_probe.py --base-url http://127.0.0.1:58483 --fixture /tmp/e6-fixture.json --phase normal --output /tmp/e6-normal.json
python manage.py test --settings=config.settings.ci --noinput
python manage.py check --settings=config.settings.test
python manage.py makemigrations --check --dry-run --settings=config.settings.test
```

## Lectura de artefactos

`load-normal.json` es la ejecución controlada, sin seed/SDK concurrentes. `load-quota-edge.json` mide append y revisión antes del ajuste de cohorte; `load-review-final.json` vuelve a medir los GET en la imagen final con la regresión corregida. El append no cambió entre esas imágenes. Los presupuestos se fijaron antes de medir: POST p95 750 ms; GET críticos p95 500 ms y aumento <=200 ms; append al límite 2.000 ms; resumen al límite 5.000 ms para un operador.

`sql-audit-before-purge.json` y `status-after-purge.json` corresponden a momentos distintos: la segunda ya no tiene los 500.000 eventos del proyecto grande. El tamaño físico puede permanecer asignado y reutilizable. La cuota diaria solo registra lo admitido por API; el seed masivo de capacidad no se presenta como ingesta diaria real. Los histogramas operativos son globales y no equivalen al p95 HTTP del benchmark.

El único error de red en `web-clock.json` es la respuesta descartada intencionalmente después del commit para verificar el reintento idéntico. La prueba no promete envío con el navegador cerrado. Los resultados no acreditan Railway, itch.io, teléfono físico, alertas/scheduler reales ni caducidad de backups del proveedor. Esas verificaciones preceden la ronda E7.
