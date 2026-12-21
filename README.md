# DriveSincro — Sincronizador de Google Drive para Linux (Debian / Ubuntu)

![Plataforma](https://img.shields.io/badge/Plataforma-Debian%20%2F%20Ubuntu%20(.deb)-2563eb)
![Linux Mint](https://img.shields.io/badge/Probado%20en-Linux%20Mint%2022.x%20%2F%20Ubuntu%2024.04-16a34a)
![Python](https://img.shields.io/badge/Python-3.10%2B-3776ab)
![Licencia](https://img.shields.io/badge/Licencia-MIT-lightgrey)

**DriveSincro** es una aplicación nativa de escritorio (GTK3) para Linux que sincroniza tu cuenta de **Google Drive** directamente con una carpeta de tu disco duro de forma **bidireccional y en tiempo real**, al estilo de *Google Drive para ordenadores* en Windows.

> [!IMPORTANT]
> **Compatibilidad actual (solo Debian y Ubuntu):**
> Por el momento, **DriveSincro únicamente está disponible para distribuciones basadas en Debian y Ubuntu** mediante instalador `.deb` (por ejemplo: **Linux Mint 21/22**, **Ubuntu 22.04/24.04+**, **Debian 12+**, **Pop!_OS**, **Zorin OS**, **elementary OS**, **MX Linux**, **KDE neon**, etc.).
> Aún **no** existen paquetes oficiales para distribuciones basadas en Arch Linux, Fedora/RHEL (`.rpm`) ni openSUSE.

---

## Características principales

- **Descarga completa organizada**: Replica toda la estructura de carpetas de *Mi unidad* en tu disco local (por defecto `~/GoogleDrive`).
- **Sincronización bidireccional en tiempo real**:
  - **Local → Nube (instantáneo con `inotify`)**: Cualquier archivo o carpeta que crees, edites, renombres, muevas o elimines en tu carpeta local se refleja automáticamente en Google Drive mediante subidas reanudables.
  - **Nube → Local (Google Drive Changes API)**: Los cambios hechos desde la web o tu celular se descargan y aplican automáticamente en tu PC.
- **Documentos nativos de Google (Docs, Sheets, Slides)**:
  - **Modo recomendado (igual que Drive para Windows)**: crea accesos directos `.gdoc`, `.gsheet`, `.gslides`, `.gdraw` y `.gform` que al hacer doble clic desde tu gestor de archivos (Nemo, Nautilus, Thunar, etc.) se abren directamente en el navegador.
  - **Modo opcional en *Opciones***: exportarlos automáticamente como `.docx`, `.xlsx`, `.pptx` editables con LibreOffice.
- **Protección contra pérdida de datos**:
  - **Conflictos simultáneos**: si un archivo se edita en local y en la nube antes de sincronizarse, conserva ambas versiones creando `archivo (conflicto YYYY-MM-DD HH-MM-SS).ext`.
  - **Eliminación reversible**: borrar localmente mueve el archivo a la Papelera de Google Drive; borrar en la nube lo envía a la Papelera de Linux (`~/.local/share/Trash`).
- **Integración nativa con el escritorio Linux**:
  - Asistente guiado de 4 pasos en el primer inicio para configurar OAuth 2.0 e iniciar sesión con Google.
  - Icono en la bandeja del sistema (Cinnamon, MATE, Xfce, GNOME con AppIndicator) con estado en tiempo real.
  - Panel de control GTK3 con barra de almacenamiento, actividad en vivo, configuración y visor de registros.
  - Acceso directo automático **Google Drive** en el panel lateral del gestor de archivos (Nemo/GTK3) e inicio automático opcional.

---

## Requisitos del sistema

- Distribución Linux basada en **Debian** o **Ubuntu** (ej. **Linux Mint 22.x**, **Ubuntu 24.04/22.04**, **Debian 12+**).
- Python 3.10 o superior (incluido por defecto en todas las versiones soportadas).
- Todas las demás dependencias del sistema (`python3-gi`, `gir1.2-gtk-3.0`, `python3-requests`, `python3-watchdog`, `xdg-utils`, `shared-mime-info`) se instalan automáticamente al instalar el paquete `.deb`.

---

## Instalación (Debian / Ubuntu / Linux Mint)

### 1. Descargar el paquete `.deb`
Descarga el último instalador `drivesincro_1.0.0-1_all.deb` desde la sección de [**Releases**](https://github.com/grijalbamontoya-code/drivesincro/releases/latest).

### 2. Instalar
- **Opción A — Terminal (recomendado en cualquier distro Debian/Ubuntu):**
  ```bash
  sudo apt update
  sudo apt install ./drivesincro_1.0.0-1_all.deb
  ```
- **Opción B — Interfaz gráfica (Linux Mint / GDebi):**
  Haz doble clic sobre `drivesincro_1.0.0-1_all.deb` y pulsa **Instalar paquete**.

### 3. Abrir la aplicación
Búscala en el menú de aplicaciones (*Internet → DriveSincro*) o ejecútala desde la terminal:
```bash
drivesincro
```

---

## Primer inicio: configurar acceso OAuth de Google (gratis, una sola vez)

Por política de seguridad de Google, cualquier cliente de escritorio open-source necesita un **ID de cliente OAuth 2.0** gratuito creado en tu propia cuenta de Google Cloud Console (el asistente de DriveSincro también incluye esta guía paso a paso):

1. Entra a [Google Cloud Console](https://console.cloud.google.com/) con tu cuenta de Google.
2. Crea un proyecto nuevo (por ejemplo: `DriveSincro`).
3. Ve a **APIs y servicios → Biblioteca**, busca **Google Drive API** y haz clic en **Habilitar**.
4. Ve a **Google Auth Platform / Pantalla de consentimiento OAuth**:
   - Selecciona **Externo** (para cuentas `@gmail.com`).
   - Ingresa un nombre de app (`DriveSincro`) y tu correo.
   - En **Público / Usuarios de prueba**, haz clic en **Add users** y añade tu correo de Google.
5. Ve a **Credenciales → Crear credenciales → ID de cliente de OAuth**:
   - Tipo de aplicación: **App de escritorio** (*Desktop app*).
   - Haz clic en **Crear** y luego en **Descargar JSON**.
6. En el **Paso 2** del asistente de DriveSincro, selecciona ese archivo `credentials.json` (o pega el *Client ID* y *Client Secret*), pulsa **Iniciar sesión con Google**, elige tu carpeta local y ¡listo!

---

## Comandos de terminal (CLI)

| Comando | Descripción |
| --- | --- |
| `drivesincro` | Abre DriveSincro (o trae al frente la ventana si ya está activo) |
| `drivesincro --minimized` | Inicia directamente en la bandeja del sistema |
| `drivesincro --wizard` | Vuelve a abrir el asistente de configuración inicial |
| `drivesincro status` | Muestra el estado actual en JSON (archivos, espacio usado, cuenta) |
| `drivesincro sync` | Comprueba cambios remotos en Google Drive inmediatamente |
| `drivesincro rescan` | Ejecuta una reconciliación completa local ↔ nube |
| `drivesincro pause` / `resume` | Pausa o reanuda la sincronización |
| `drivesincro quit` | Detiene DriveSincro limpiamente |
| `drivesincro-open archivo.gdoc` | Abre un acceso directo de Google Workspace en el navegador |

---

## Compilar el paquete `.deb` desde el código fuente

```bash
git clone https://github.com/grijalbamontoya-code/drivesincro.git
cd drivesincro
./packaging/build-deb.sh
```

El instalador se generará en `dist/drivesincro_1.0.0-1_all.deb`.

Si deseas distribuir un `.deb` con tus propias credenciales OAuth preinstaladas en `/etc/drivesincro/credentials.json`:
```bash
./packaging/build-deb.sh --credentials /ruta/a/tu/credentials.json
```

> [!WARNING]
> Nunca subas tu archivo `credentials.json` ni `token.json` a un repositorio público de GitHub. Ambos están incluidos en `.gitignore`.

---

## Ejecutar pruebas automáticas

```bash
sudo apt-get install -y python3-pytest xvfb
PYTHONPATH=. xvfb-run -a /usr/bin/python3 -m pytest -v tests/
```

---

## Licencia

Distribuido bajo la licencia **MIT**. Consulta el archivo [LICENSE](LICENSE) para más detalles.
