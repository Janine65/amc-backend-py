# AMC Backend (`janine65/amcbackend`)

FastAPI-Backend der internen Vereinsverwaltung des Auto-Moto-Club Swissair (Mitglieder, Anlässe, Meisterschaften, Buchhaltung inkl. Swiss QR-Rechnung und E-Mail-Versand).

## Stack

- Python 3.15.2 / FastAPI 0.165.2 / SQLAlchemy 2.1.10 (async) / PostgreSQL
- Uvicorn auf Port **3001**
- Alembic-Migrationen, Excel-Export (openpyxl), PDF/QR-Bill (reportlab, qrbill)

## Tags

| Tag      | Bedeutung                                      |
| -------- | ---------------------------------------------- |
| `latest` | aktueller Build von `main`                     |
| `x.y.z`  | Release-Version (entspricht `PACKAGE_VERSION`) |

## Verwendung

```bash
docker run -d --name amcbackend \
  -p 3001:3001 \
  --env-file .env-prod \
  -v /pfad/zu/documents:/usr/src/app/documents \
  janine65/amcbackend:latest
```

Health-Endpoint: `GET http://localhost:3001/health` – Swagger-UI unter `/api`.
Das Image läuft als UID/GID `10001`. Eingebundene Verzeichnisse für Dokumente,
Uploads, Exporte und Logs müssen für diese UID schreibbar sein.

## Synology: Migration von Revision 0009 auf 0019

Der Backend-Start fuehrt **keine Migrationen** mehr aus. Im Synology-Compose
gibt es dafuer den Dienst `amc-migration` im manuell aktivierten Profil
`migration`. Er verwendet dasselbe Backend-Image, aber ausschliesslich
`.env.migration.prod` mit dem Owner-Konto `postgres`. Der laufende Backend-Dienst
erhaelt nur `.env.prod` mit den beiden Laufzeitrollen. Der Migrationsdienst hat
keine Ports oder Anwendungsvolumes und wird nach jedem Aufruf entfernt.

### 1. Vor dem Wartungsfenster

- Den gesamten Ablauf zuerst mit einer **isolierten Kopie der Produktions-DB**
  und deren PostgreSQL-Version proben. Nicht mit der normalen Test-App auf
  diese Kopie zugreifen: Ihr Bereinigungsjob kann Besucherdaten loeschen.
- Backend-, Verwaltungs-Frontend- und Homepage-Images gemeinsam bauen und
  veroeffentlichen. Das Backend-Image muss die Revisionen bis
  `0019_auth_passkey` und die Dateien unter `scripts/` enthalten.
- Bisherige Image-IDs aller drei laufenden Container, Compose-Konfiguration
  und Alembic-Stand fuer den Rueckfall festhalten. Alte Images nicht entfernen.
  Fuer den Rollout feste Release-Tags/Digests bevorzugen; bei `latest` zwischen
  Migration und Start **nicht erneut pullen**.
- Bestehende JWT-/MFA-/Abmelde-/Analytics-Schluessel unveraendert sichern.
  Ein Verlust des MFA-Schluessels verhindert bestehende Anmeldungen.
- Die bereits angelegten Rollen `amc_admin` und `amc_homepage` muessen
  `LOGIN`, aber weder Superuser-, CREATEDB-, CREATEROLE-, BYPASSRLS-Rechte
  noch Rollenmitgliedschaften haben. Sie duerfen keine Anwendungsobjekte
  besitzen. Das Rechte-Skript bricht andernfalls ab.
- Die UID/GID im Compose ist derzeit `1000:1000`, im Image `10001:10001`.
  Die vorhandenen Dateirechte auf Dokumente, Uploads, Exporte und Logs fuer
  den tatsaechlich konfigurierten Benutzer pruefen; hier nicht pauschal aendern.

Neben dem Synology-Compose eine geschuetzte `.env.migration.prod` anhand von
[.env.migration.prod.example](./.env.migration.prod.example) anlegen:

```dotenv
APP_ENV=production
DATABASE_URL=postgresql+asyncpg://postgres:URL_ENCODED_PASSWORD@DB_HOST:5432/DB_NAME
```

In der **separaten** `.env.prod` die vorhandenen anderen Werte beibehalten
und diese Einstellungen pruefen:

```dotenv
APP_ENV=production
DATABASE_ROLE_MODE=dual
DATABASE_URL=postgresql+asyncpg://amc_admin:URL_ENCODED_PASSWORD@DB_HOST:5432/DB_NAME
HOMEPAGE_DATABASE_URL=postgresql+asyncpg://amc_homepage:URL_ENCODED_PASSWORD@DB_HOST:5432/DB_NAME
PASSWORD_RESET_SECRET=REPLACE_WITH_SEPARATE_RANDOM_SECRET_AT_LEAST_32_CHARACTERS
PASSWORD_RESET_URL=https://interna.automoto-sr.ch/account/reset-password
```

Beide Laufzeit-URLs und die Migrations-URL muessen dieselbe Datenbank
adressieren. Den aus Containern erreichbaren DB-Host verwenden, **nicht
`localhost`**. Sonderzeichen im Passwort URL-kodieren; bei Compose auch dessen
Interpolation beachten, insbesondere bei `$`. Keine Zugangsdaten ins
Repository oder in Shell-Befehle schreiben. Env-Dateien nur fuer den
Deploy-Benutzer lesbar machen. `.env.migration.prod` nie dem Backend zuordnen.
Ein bereits gesetztes Reset-Secret nicht unnoetig ersetzen.

### 2. Wartung und Sicherung

Die folgenden Compose-Befehle **auf der Synology im bestehenden
Compose-Projektverzeichnis** ausfuehren; denselben Projektnamen wie bisher
verwenden. Erst die Konfiguration pruefen und Images herunterladen:

```bash
docker compose config --quiet
docker compose --profile migration pull amc-migration amcbackend amcfrontend amchomepage
docker compose --profile migration run --rm --no-deps amc-migration alembic current
```

Vor dieser Umstellung wird `0009_auth_mfa` erwartet. Bei einem anderen Stand
nicht stempeln, sondern die Abweichung klaeren.

Wartungsseite am Reverse Proxy aktivieren und Schreibzugriffe sperren,
dann die Anwendungen stoppen:

```bash
docker compose stop amcfrontend amchomepage amcbackend
```

Mit passenden PostgreSQL-Client-Werkzeugen einen vollstaendigen Custom-Dump
einschliesslich Objektdefinitionen und Berechtigungen erstellen, z. B.:

```bash
pg_dump -h DB_HOST -p DB_PORT -U postgres -d DB_NAME \
  --format=custom --file=amc-before-schema-migration.dump
pg_restore --list amc-before-schema-migration.dump
```

Das Passwort interaktiv eingeben. Der Dump enthaelt vertrauliche Daten und
gehoert in geschuetzten Backup-Speicher, nicht ins Repository. Auch
Dokumente/Belege/Uploads und die geschuetzte Konfiguration sichern.
`pg_restore --list` prueft nur das Inhaltsverzeichnis: Eine erfolgreiche
Wiederherstellung in eine isolierte DB ist Voraussetzung fuer den Rollout.

### 3. Migration, Rechte und lesende Kontrolle

Jeden Befehl einzeln ausfuehren. **Bei einem Fehler nicht fortfahren und
keine Anwendung starten.**

```bash
docker compose --profile migration run --rm --no-deps amc-migration
docker compose --profile migration run --rm --no-deps amc-migration \
  python -m scripts.database_roles grant
docker compose --profile migration run --rm --no-deps amc-migration \
  python -m scripts.database_roles verify
docker compose --profile migration run --rm --no-deps amc-migration alembic current
```

Erwarteter Endstand: `0019_auth_passkey (head)`.
Die Migration verschiebt die Tabellen und korrigiert die Journaltrigger;
`public.alembic_version` und die vorhandenen Triggerfunktionen bleiben in
`public`. **Kein `alembic stamp head` verwenden.**

`grant` fuehrt [grant_database_roles.sql](./scripts/grant_database_roles.sql)
als zusammenhaengende Transaktion aus und kann erneut aufgerufen werden.
Es legt weder Rollen noch Passwoerter an. Fuer neue Objekte werden keine
pauschalen Default-Rechte vergeben; nach kuenftigen Migrationen ist die
Rechtevergabe erneut zu pruefen und gegebenenfalls anzupassen.
Auch wenn die Datenbank bereits auf `0019_auth_passkey` steht, muessen nach
dem Update des Backend-Images die beiden Befehle `grant` und `verify` oben
erneut mit dem Migrationskonto ausgefuehrt werden. Dadurch erhaelt `amc_admin`
Zugriff auf die Passkey-Tabellen und deren Sequenz; `amc_homepage` nicht.

`verify` fuehrt [verify_database_roles.sql](./scripts/verify_database_roles.sql)
in einer Read-only-Transaktion aus. Es kontrolliert den Versionsstand,
Rollen, notwendige Tabellen-/Spalten-/Sequenz-/Funktionsrechte und unzulaessige
Homepage-Zugriffe sowie alte Journal-Verweise. Ein Fehler erzeugt einen
Exit-Code ungleich null. Die Pruefung ersetzt weder echte Logins mit beiden
Laufzeitrollen noch einen Funktionstest. Bestehende `PUBLIC`-/Altberechtigungen
muessen bei einem Fehler gezielt untersucht werden; nicht pauschal in einer
eventuell gemeinsam genutzten Datenbank entziehen.

### 4. Start und Freigabe

```bash
docker compose up -d --no-deps amcbackend
docker compose ps
curl --fail http://127.0.0.1:3001/health
docker compose logs --tail=80 amcbackend
```

Erst nach fehlerfreiem Backend-Start Verwaltungs-Frontend und Homepage starten:

```bash
docker compose up -d --no-deps amcfrontend amchomepage
```

Noch vor Freigabe der Wartungsseite die tatsaechlichen Verbindungen beider
Rollen, Login **mit MFA**, Adressen, Buchhaltung/Belege, oeffentliche News,
Ranglisten, Agenda, Kontakt und Anmeldung pruefen. Passwort-Reset nur mit
einem kontrollierten Konto testen. Rechnungsstellung erzeugt Buchungen und
versendet echte E-Mails; nicht als beliebig wiederholbaren Healthcheck nutzen.
Beim ersten Backend-Start laeuft der regulaere Besucher-Bereinigungsjob.

### Rueckfall

Bei Fehlern die Wartungssperre beibehalten. Solange keine Anwendung mit dem
neuen Schema geschrieben hat, kann der Owner mit dem **neuen Image**
`alembic downgrade 0009_auth_mfa` ausfuehren. Danach muessen auch die alten
Images und deren bisherige Konfiguration/Rollenrechte wiederhergestellt und
geprueft werden. Die neuen Rechte werden durch Alembic nicht zurueckgesetzt;
offene Reset-Links gehen beim Downgrade verloren.

Nach neuen Schreibzugriffen oder dem Start des Bereinigungsjobs nicht blind
ein Backup restaurieren: Neue Daten beziehungsweise bereits versendete
E-Mails und externe Effekte zuerst beurteilen. Ein Restore erfordert
gesonderte Freigabe und einen geprueften Datenabgleich.

## Umgebungsvariablen

| Variable                   | Pflicht   | Beschreibung                                                           |
| -------------------------- | --------- | ---------------------------------------------------------------------- |
| `APP_ENV`                  | nein      | `development` / `test` / `production` (Default im Image: `production`) |
| `DATABASE_URL`             | ja\*      | z. B. `postgresql+asyncpg://user:pwd@host:5432/amcadmin`               |
| `DB_PASSWORD`              | ja\*      | Alternative zu `DATABASE_URL` (URL wird aus config.json aufgebaut)     |
| `JWT_SECRET`               | ja        | Signierschlüssel für Auth-Tokens (min. 32 Zeichen)                     |
| `JWT_EXPIRES_IN`           | nein      | Token-Lebensdauer in Sekunden (Default 3600)                           |
| `CORS_ORIGIN`              | ja        | erlaubte Origins, kommasepariert                                       |
| `SMTP_PWD_JANINEFRANKEN`   | ja\*\*    | SMTP-Passwort der Signatur „JanineFranken“                             |
| `SMTP_PWD_HANSJOERGDUTLER` | ja\*\*    | SMTP-Passwort der Signatur „HansjoergDutler“                           |
| `UNSUBSCRIBE_SECRET`       | empfohlen | Secret für signierte One-Click-Abmeldelinks in Massen-E-Mails          |
| `CLOUDFLARE_TURNSPIKE_SITEKEY` | für öffentliche Formulare | Öffentlicher Turnstile Site Key |
| `CLOUDFLARE_TURNSPIKE_SECRET` | für öffentliche Formulare | Geheimer Turnstile-Schlüssel, nur im Backend |
| `CLOUDFLARE_LOGIN_SITEKEY` / `CLOUDFLARE_LOGIN_SECRET` | für Login | Separater Turnstile Site Key und geheimer Schlüssel |
| `CLOUDFLARE_LOGIN_HOSTNAME` | für Login | Exakter Verwaltungs-Hostname für die Tokenprüfung |
| `MFA_ENCRYPTION_KEY` | für 2FA | Persistenter Fernet-Schlüssel zur Verschlüsselung der Authenticator-Geheimnisse |

\* eines von beiden. \*\* nur für E-Mail-Versand nötig.

Die Umstellung erfordert `alembic upgrade head`, ein gemeinsam aktualisiertes
Verwaltungs-Frontend und funktionierenden SMTP-Versand. Alte Tokens werden
abgewiesen. Der OAuth2-Passwort-Endpunkt `/auth/token` ist deaktiviert.
Einrichtungs- und Entwicklungsmodusdetails stehen im
[README](./README.md#anmeldung-mit-zwei-faktor-authentifizierung).

## Spam-Schutz in Kontaktformular und Anlass-Anmeldungen

Die beiden Turnstile-Variablen müssen in der Backend-Laufzeitumgebung gesetzt
sein (bei Docker in der über `--env-file` geladenen Datei). Die Schreibweise
`TURNSPIKE` entspricht den bestehenden Variablennamen.
`GET /public/turnstile` liefert ausschliesslich den öffentlichen Site Key.
`POST /public/kontakt` und `POST /public/anmeldung` verlangen `turnstile_token`
und prüfen das Token bei Cloudflare mit der jeweiligen Aktion `kontakt` bzw.
`anmeldung`, bevor etwas gespeichert oder eine E-Mail versendet wird.
Ein Token für das Kontaktformular gilt nicht für eine Anmeldung und umgekehrt.
Fehlende/ungültige Tokens werden abgelehnt; bei einem Ausfall
oder fehlender Konfiguration wird HTTP 503 zurückgegeben, ohne Captcha-Fallback.
Honeypot und das bestehende Rate-Limit bleiben aktiv. Die Rechenaufgabe wird
von beiden Formularen nicht mehr verwendet; der bisherige
`GET /public/captcha`-Endpunkt bleibt aus Kompatibilitätsgründen bestehen.

Backend und Homepage müssen gemeinsam aktualisiert werden. Die Homepage benötigt
keinen Secret Key und lädt den Site Key serverseitig vom Backend. Im
Cloudflare-Widget müssen die tatsächlich verwendeten Homepage-Hostnamen
freigegeben sein (für lokale Tests gegebenenfalls auch `localhost`).

## Volumes

### Besucherstatistik

Vor dem Start `alembic upgrade head` ausführen und Backend, Homepage und
Verwaltungs-Frontend gemeinsam aktualisieren.
`ANALYTICS_SECRET` (zufällig, mindestens 32 Zeichen) muss in Backend und
Homepage identisch gesetzt werden. Ohne Schlüssel bleibt nur der alte
Gesamtzähler aktiv. Der Schlüssel darf nicht ins Verwaltungs-Frontend gelangen.

Für Länder eine lokale Country-MMDB-Datei read-only ins Backend einbinden,
z. B. `-v /volume1/geoip/GeoLite2-Country.mmdb:/geoip/country.mmdb:ro`, und
`GEOIP_COUNTRY_DB=/geoip/country.mmdb` setzen. Die Datei separat bereitstellen
und regelmäßig aktualisieren. Ohne Datei: Land „Unbekannt“; keine externen
GeoIP-Anfragen. Ein ungültiger konfigurierter Pfad verhindert den Start.

Ein täglicher Löschlauf entfernt Einzelbesuche samt Seitenaufrufen nach
365 Tagen, erstmalig beim Start (auch bei deaktivierter neuer Erfassung).
Die Statistik ist für eingeloggte Rollen `user`/`admin` sichtbar, nicht öffentlich.
Erfassung ohne Einwilligungsdialog und Infrastruktur-Logs vor dem Einsatz
rechtlich prüfen. Details und Messgrenzen: [README](./README.md#besucherstatistik).

| Pfad im Container        | Zweck                                       |
| ------------------------ | ------------------------------------------- |
| `/usr/src/app/documents` | erzeugte Dokumente (QR-Rechnungen, Exporte) |
| `/usr/src/app/public`    | assets, exports und imports                 |
| `/usr/src/app/logs`      | System Logfiles                             |

## Zusammenspiel

Wird üblicherweise zusammen mit [`janine65/amcfrontend`](https://hub.docker.com/r/janine65/amcfrontend) betrieben; das Frontend-nginx proxied `/amcbackend/` auf diesen Service (Compose-Servicename `amcbackend`, Port 3001).
