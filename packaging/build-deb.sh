#!/usr/bin/env bash
set -euo pipefail

# Constructor reproducible del paquete .deb de DriveSincro para Linux Mint 22.x (Ubuntu 24.04+)
# Uso:
#   ./packaging/build-deb.sh
#   ./packaging/build-deb.sh --credentials /ruta/a/credentials.json

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="1.0.0"
PKG_NAME="drivesincro"
ARCH="all"
CREDENTIALS_PATH=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --credentials)
      CREDENTIALS_PATH="${2:-}"
      shift 2
      ;;
    --version)
      VERSION="${2:-1.0.0}"
      shift 2
      ;;
    -h|--help)
      echo "Uso: $0 [--credentials /ruta/a/credentials.json] [--version 1.0.0]"
      exit 0
      ;;
    *)
      echo "Opción desconocida: $1" >&2
      exit 1
      ;;
  esac
done

DIST_DIR="${ROOT_DIR}/dist"
STAGE_DIR="$(mktemp -d)"
chmod 0755 "${STAGE_DIR}"
trap 'rm -rf "${STAGE_DIR}"' EXIT

mkdir -p "${DIST_DIR}"
mkdir -p \
  "${STAGE_DIR}/DEBIAN" \
  "${STAGE_DIR}/usr/bin" \
  "${STAGE_DIR}/usr/lib/${PKG_NAME}" \
  "${STAGE_DIR}/usr/share/applications" \
  "${STAGE_DIR}/usr/share/mime/packages" \
  "${STAGE_DIR}/usr/share/icons/hicolor/scalable/apps" \
  "${STAGE_DIR}/usr/share/doc/${PKG_NAME}" \
  "${STAGE_DIR}/usr/share/man/man1"

# 1. Copiar código fuente limpio (sin __pycache__ ni .pyc)
cp -r "${ROOT_DIR}/drivesincro" "${STAGE_DIR}/usr/lib/${PKG_NAME}/drivesincro"
find "${STAGE_DIR}/usr/lib/${PKG_NAME}" -name "__pycache__" -type d -exec rm -rf {} +
find "${STAGE_DIR}/usr/lib/${PKG_NAME}" -name "*.pyc" -delete

# 2. Crear ejecutables /usr/bin/drivesincro y /usr/bin/drivesincro-open usando /usr/bin/python3
cat > "${STAGE_DIR}/usr/bin/drivesincro" <<'EOF'
#!/usr/bin/python3
import sys

sys.path.insert(0, "/usr/lib/drivesincro")
from drivesincro.cli import main

raise SystemExit(main())
EOF
chmod 0755 "${STAGE_DIR}/usr/bin/drivesincro"

cat > "${STAGE_DIR}/usr/bin/drivesincro-open" <<'EOF'
#!/usr/bin/python3
import sys

sys.path.insert(0, "/usr/lib/drivesincro")
from drivesincro.cli import main_open

raise SystemExit(main_open())
EOF
chmod 0755 "${STAGE_DIR}/usr/bin/drivesincro-open"

# 3. Archivos .desktop, MIME e iconos SVG
install -m 0644 "${ROOT_DIR}/assets/desktop/drivesincro.desktop" \
  "${STAGE_DIR}/usr/share/applications/drivesincro.desktop"
install -m 0644 "${ROOT_DIR}/assets/desktop/drivesincro-open.desktop" \
  "${STAGE_DIR}/usr/share/applications/drivesincro-open.desktop"
install -m 0644 "${ROOT_DIR}/assets/mime/drivesincro-mime.xml" \
  "${STAGE_DIR}/usr/share/mime/packages/drivesincro-mime.xml"

for svg in "${ROOT_DIR}"/assets/icons/*.svg; do
  install -m 0644 "${svg}" "${STAGE_DIR}/usr/share/icons/hicolor/scalable/apps/$(basename "${svg}")"
done

# 4. Credenciales OAuth opcionales empaquetadas en /etc/drivesincro/credentials.json
if [[ -n "${CREDENTIALS_PATH}" ]]; then
  if [[ ! -f "${CREDENTIALS_PATH}" ]]; then
    echo "Error: no se encontró el archivo de credenciales: ${CREDENTIALS_PATH}" >&2
    exit 1
  fi
  mkdir -p "${STAGE_DIR}/etc/${PKG_NAME}"
  install -m 0644 "${CREDENTIALS_PATH}" "${STAGE_DIR}/etc/${PKG_NAME}/credentials.json"
  echo "/etc/${PKG_NAME}/credentials.json" > "${STAGE_DIR}/DEBIAN/conffiles"
fi

# 5. Documentación, páginas man y licencia Debian
cat > "${STAGE_DIR}/usr/share/man/man1/drivesincro.1" <<'EOF'
.TH DRIVESINCRO 1 "December 2026" "DriveSincro 1.0.0" "User Commands"
.SH NAME
drivesincro \- cliente de sincronización bidireccional con Google Drive para Linux Mint
.SH SYNOPSIS
.B drivesincro
[\fI--minimized\fR] [\fI--wizard\fR] [\fI--verbose\fR] [\fIstatus|sync|rescan|pause|resume|show|quit|open\fR]
.SH DESCRIPTION
DriveSincro sincroniza tu cuenta de Google Drive en tiempo real con una carpeta local
en Linux Mint mediante inotify y la API Changes de Google Drive.
EOF
gzip -n -9 "${STAGE_DIR}/usr/share/man/man1/drivesincro.1"
chmod 0644 "${STAGE_DIR}/usr/share/man/man1/drivesincro.1.gz"

cat > "${STAGE_DIR}/usr/share/man/man1/drivesincro-open.1" <<'EOF'
.TH DRIVESINCRO-OPEN 1 "December 2026" "DriveSincro 1.0.0" "User Commands"
.SH NAME
drivesincro-open \- abre accesos directos .gdoc, .gsheet y .gslides en el navegador
.SH SYNOPSIS
.B drivesincro-open
\fIARCHIVO\fR
.SH DESCRIPTION
Lee la URL de un archivo de acceso directo de Google Workspace generado por DriveSincro
y la abre en el navegador web predeterminado del sistema.
EOF
gzip -n -9 "${STAGE_DIR}/usr/share/man/man1/drivesincro-open.1"
chmod 0644 "${STAGE_DIR}/usr/share/man/man1/drivesincro-open.1.gz"

cat > "${STAGE_DIR}/usr/share/doc/${PKG_NAME}/copyright" <<'EOF'
Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/
Upstream-Name: drivesincro
Source: https://github.com/grijalbamontoya-code/drivesincro

Files: *
Copyright: 2026 DriveSincro Contributors
License: MIT
 Permission is hereby granted, free of charge, to any person obtaining a copy
 of this software and associated documentation files (the "Software"), to deal
 in the Software without restriction, including without limitation the rights
 to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 copies of the Software, and to permit persons to whom the Software is
 furnished to do so, subject to the following conditions:
 .
 The above copyright notice and this permission notice shall be included in all
 copies or substantial portions of the Software.
 .
 THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 SOFTWARE.
EOF
chmod 0644 "${STAGE_DIR}/usr/share/doc/${PKG_NAME}/copyright"

if [[ -f "${ROOT_DIR}/README.md" ]]; then
  install -m 0644 "${ROOT_DIR}/README.md" "${STAGE_DIR}/usr/share/doc/${PKG_NAME}/README.md"
fi

cat > "${STAGE_DIR}/usr/share/doc/${PKG_NAME}/changelog.Debian" <<EOF
${PKG_NAME} (${VERSION}-1) noble; urgency=medium

  * Lanzamiento inicial de DriveSincro para Linux Mint 22.x (Ubuntu 24.04).
  * Sincronización bidireccional en tiempo real (inotify + Changes API).
  * Asistente GTK3 OAuth 2.0 y bandeja del sistema para Cinnamon/MATE/Xfce.
  * Soporte para .gdoc/.gsheet/.gslides y exportación opcional a Office.

 -- DriveSincro Maintainers <drivesincro@example.com>  Mon, 21 Dec 2026 10:00:00 +0000
EOF
gzip -n -9 "${STAGE_DIR}/usr/share/doc/${PKG_NAME}/changelog.Debian"
chmod 0644 "${STAGE_DIR}/usr/share/doc/${PKG_NAME}/changelog.Debian.gz"

# 6. Normalizar permisos en el árbol de código
find "${STAGE_DIR}/usr/lib/${PKG_NAME}" -type d -exec chmod 0755 {} +
find "${STAGE_DIR}/usr/lib/${PKG_NAME}" -type f -exec chmod 0644 {} +

# 7. Calcular Installed-Size y generar DEBIAN/control
INSTALLED_SIZE="$(du -sk "${STAGE_DIR}/usr" $( [[ -d "${STAGE_DIR}/etc" ]] && echo "${STAGE_DIR}/etc" ) | awk '{sum += $1} END {print sum}')"

cat > "${STAGE_DIR}/DEBIAN/control" <<EOF
Package: ${PKG_NAME}
Version: ${VERSION}-1
Section: net
Priority: optional
Architecture: ${ARCH}
Installed-Size: ${INSTALLED_SIZE}
Depends: python3 (>= 3.10), python3-gi, gir1.2-gtk-3.0, python3-requests, python3-watchdog, xdg-utils, shared-mime-info
Recommends: gir1.2-ayatanaappindicator3-0.1 | gir1.2-appindicator3-0.1, gir1.2-notify-0.7, libglib2.0-bin, librsvg2-common
Maintainer: DriveSincro Maintainers <drivesincro@example.com>
Description: Sincronización bidireccional con Google Drive para Linux Mint
 DriveSincro sincroniza tu cuenta de Google Drive con una carpeta local en
 Linux Mint de forma bidireccional y en tiempo real, similar a Google Drive
 para ordenadores en Windows.
 .
 Incluye asistente de inicio de sesión con Google (OAuth 2.0), icono en la
 bandeja del sistema (Cinnamon/MATE/Xfce), detección instantánea de cambios
 locales (inotify) y en la nube (Changes API), resolución segura de conflictos,
 papelera reversible y apertura de archivos .gdoc/.gsheet/.gslides.
EOF
chmod 0644 "${STAGE_DIR}/DEBIAN/control"

# 8. Scripts maintainer postinst / prerm / postrm
cat > "${STAGE_DIR}/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e

if [ "$1" = "configure" ]; then
    python3 -m compileall -q /usr/lib/drivesincro || true
    if command -v update-mime-database >/dev/null 2>&1; then
        update-mime-database /usr/share/mime >/dev/null 2>&1 || true
    fi
    if command -v update-desktop-database >/dev/null 2>&1; then
        update-desktop-database -q /usr/share/applications >/dev/null 2>&1 || true
    fi
    if command -v gtk-update-icon-cache >/dev/null 2>&1; then
        gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor >/dev/null 2>&1 || true
    fi
fi

exit 0
EOF
chmod 0755 "${STAGE_DIR}/DEBIAN/postinst"

cat > "${STAGE_DIR}/DEBIAN/prerm" <<'EOF'
#!/bin/sh
set -e

if [ "$1" = "remove" ] || [ "$1" = "purge" ] || [ "$1" = "upgrade" ]; then
    find /usr/lib/drivesincro -name "__pycache__" -type d -exec rm -rf {} + 2>/dev/null || true
    find /usr/lib/drivesincro -name "*.pyc" -delete 2>/dev/null || true
fi

exit 0
EOF
chmod 0755 "${STAGE_DIR}/DEBIAN/prerm"

cat > "${STAGE_DIR}/DEBIAN/postrm" <<'EOF'
#!/bin/sh
set -e

if [ "$1" = "remove" ] || [ "$1" = "purge" ]; then
    if command -v update-mime-database >/dev/null 2>&1; then
        update-mime-database /usr/share/mime >/dev/null 2>&1 || true
    fi
    if command -v update-desktop-database >/dev/null 2>&1; then
        update-desktop-database -q /usr/share/applications >/dev/null 2>&1 || true
    fi
    if command -v gtk-update-icon-cache >/dev/null 2>&1; then
        gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor >/dev/null 2>&1 || true
    fi
fi

exit 0
EOF
chmod 0755 "${STAGE_DIR}/DEBIAN/postrm"

# 9. Generar md5sums
(
  cd "${STAGE_DIR}"
  find usr $( [[ -d etc ]] && echo etc ) -type f -print0 | sort -z | xargs -0 md5sum > DEBIAN/md5sums
)
chmod 0644 "${STAGE_DIR}/DEBIAN/md5sums"

# 10. Construir el archivo .deb con permisos root:root
OUT_DEB="${DIST_DIR}/${PKG_NAME}_${VERSION}-1_${ARCH}.deb"
dpkg-deb --root-owner-group --build "${STAGE_DIR}" "${OUT_DEB}"

echo "Paquete .deb generado correctamente: ${OUT_DEB}"
