# Mi Tutoría

App personal de Josefina para su programa de tutoría bilingüe (niños de 3 a 6 años).

- **Familias y niños:** datos de contacto, salud, permisos, metas, estado (interesada → activa).
- **Clases:** calendario semanal, clases individuales o en pareja, repetir cada semana.
- **Reglas automáticas:** niños de 3–4 años máximo 1 hora al día (225 ILCS 10/3 d-5),
  solo 3 años o más, máximo 2 niños por clase, sin choques de horario, y clases en casa solo
  con licencia Home Occupation de Chicago (máx. 2 a la vez, 10 al día).
- **Dinero:** pagos, saldo por familia, 25% para impuestos.
- **Progreso:** evaluaciones cada 6 semanas y notas para los padres.
- **Materiales:** volante imprimible, mensajes para WhatsApp, formulario de inscripción.

Usa la misma base de datos y la misma contraseña que *Mi Búsqueda* (tablas con prefijo `tut_`).

## Correr en tu computadora

```
pip install -r requirements.txt
uvicorn app.main:app --reload
```

## Variables en Render

`DATABASE_URL`, `SECRET_KEY`, `PYTHON_VERSION=3.12.7`, `APP_TZ=America/Chicago`.
Comando de inicio: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
