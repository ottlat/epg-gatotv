# EPG GatoTV

Generador automático de XMLTV desde [GatoTV - Guía completa](https://www.gatotv.com/guia_tv/completa).

## Qué hace

- Ejecuta cada 6 horas mediante GitHub Actions.
- Permite ejecución manual desde la pestaña Actions.
- Genera `public/epg.xml` y `public/epg.xml.gz`.
- Valida el XML antes de reemplazar los archivos.
- Publica ambos archivos mediante GitHub Pages.
- Usa `America/Lima` como zona horaria predeterminada.

## Activación

1. Crea un repositorio público llamado `epg-gatotv`.
2. Sube todos los archivos de este proyecto respetando las carpetas.
3. En GitHub abre **Settings → Actions → General** y habilita permisos de escritura para Actions:
   **Workflow permissions → Read and write permissions**.
4. Abre **Settings → Pages**. En **Build and deployment**, selecciona **GitHub Actions**.
5. Abre **Actions → Actualizar EPG GatoTV → Run workflow**.
6. Revisa los registros. Si termina correctamente, Pages publicará los archivos.

## URLs

Sustituye `TU_USUARIO` por tu usuario de GitHub:

- XML: `https://TU_USUARIO.github.io/epg-gatotv/epg.xml`
- GZIP: `https://TU_USUARIO.github.io/epg-gatotv/epg.xml.gz`

## Importante: compatibilidad del HTML de GatoTV

GatoTV puede modificar su estructura HTML. El scraper usa los selectores históricos `tbl_EPG_row`, `tbl_EPG_TimesColumn`, `div_program_title_on_channel` y `div_episode_programa_on_channel`. Si la web cambia esos selectores, la ejecución fallará deliberadamente en vez de publicar una guía vacía o incompleta.

Antes de usar la URL en producción, comprueba el resultado en **Actions → logs** y abre los XML publicados. Este proyecto es un punto de partida que requiere validar la extracción real contra la versión actual de GatoTV.

## Frecuencia

GitHub Actions programa la tarea cada 6 horas. GitHub puede retrasar las ejecuciones programadas cuando hay alta demanda; no es una garantía de ejecución exacta al minuto.

## Zona horaria

La salida está configurada para `America/Lima`. Verifica que las horas mostradas por GatoTV correspondan a esa zona. Si GatoTV sirve horarios en otra zona, ajusta `EPG_TIMEZONE` y la conversión antes de publicar.
