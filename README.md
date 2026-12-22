# amc-backend-py

Python / FastAPI für die AMC Internal Application.

## Stack

- **Python >=3.15**, validiert mit **3.15.2** (auch Docker-Laufzeit)
- **FastAPI 0.165.2** + Uvicorn 0.55.0
- **SQLAlchemy 2.1.10 (async, asyncpg)** + Alembic
- **Pydantic v2** + `pydantic-settings`
- **PyJWT** für JWT, **pwdlib[bcrypt]** für Passwort-Hashing
- **openpyxl** (Excel), **reportlab** (PDF), **qrbill** (Swiss QR-Bill)
- **fastapi-mail** für SMTP

Das bestehende Prisma-Schema wird mit manuellen Alembic-Revisionen
weitergeführt. Revision `0010_fachliche_schemas` verschiebt die bestehenden
Tabellen aus `public` in fachliche Schemas; die Modelle verwenden diese
Schemanamen explizit. Revision `0011_public_views` ergänzt eingeschränkte
Sichten und eine aggregierte Adressübersicht für öffentliche Endpunkte.
Revision `0012_published_content_views` ergänzt Sichten für veröffentlichte
News und Berichte. Revision `0013_public_rankings` beschränkt öffentliche
Ranglisten auf freigegebene Jahre und aktive Einträge und kürzt Nachnamen.
Revision `0014_public_events` ergänzt eingeschränkte Sichten für Agenda und
Anmeldung sowie eine Funktion für die Anlassübersicht. Revision
`0015_public_addresses` begrenzt die Mitgliedszuordnung und E-Mail-Abmeldung
auf Datenbankfunktionen. `0016_password_reset` ergänzt einmalige Reset-Tokens
und eine Sitzungsversionsnummer für Benutzer. `0017_journal_trigger_schema`
aktualisiert den Tabellenverweis in der vorhandenen Funktion
`public."setJournalNo"`; das Migrationskonto muss deren Eigentümer sein.
Beim Downgrade wird der alte Verweis wiederhergestellt und funktioniert erst
nach der Rückmigration der Tabellen nach `public`.
`0018_journal_extract_year` ersetzt in `public."setJournalNo"` und
`public."setYear"` die Aufrufe der Hilfsfunktion `year(...)` durch
`EXTRACT(YEAR FROM ...)`. Das Migrationskonto muss Eigentümer beider
Triggerfunktionen sein. Die Hilfsfunktion `public.year` bleibt für den
Downgrade bestehen; die aktualisierten Trigger benötigen sie nicht mehr.

**Vor dem Start dieser Version** die Migration während eines Wartungsfensters
mit einem geeigneten Migrationskonto ausführen. Zuerst ein Backup erstellen
und das Verfahren auf einer Datenbankkopie prüfen. Die Migration und das
Backend-Update müssen zusammen erfolgen; ältere Backend-Versionen erwarten
weiterhin Tabellen in `public`. Die Rückmigration verschiebt die Tabellen
zurück und lässt die angelegten Schemas bestehen.

Der Standard `DATABASE_ROLE_MODE=single` verwendet weiterhin für alle
Endpunkte die bisherige Datenbankverbindung. `dual` trennt die DB-Zugriffe
in die Rollen `amc_homepage` und `amc_admin`. Der Produktionsrollout mit
separatem Migrationscontainer, Backup, Rechtevergabe und Verifikation ist im
[Docker-README](./README.docker.md#synology-migration-von-revision-0009-auf-0019)
beschrieben und muss zuerst auf einer Produktionskopie geprobt werden.
Die öffentliche Reset-Anforderung verwendet eine
eingeschränkte Datenbankfunktion; die tokengeprüfte Bestätigung verwendet
die Admin-Verbindung. Beide Zugangsdaten liegen im selben Backend-Prozess,
die Rollen schützen daher nicht vor einer vollständigen Prozesskompromittierung.
Allein die neuen Schemas trennen keine Zugriffsrechte.

Für den isolierten Test werden beide LOGIN-Rollen ohne erhöhte Rechte separat
angelegt und die Rechte von einem geeigneten Datenbank-Owner mit
`scripts/grant_database_roles.sql` vergeben. Die Homepage-Verbindung wird über
`HOMEPAGE_DATABASE_URL` konfiguriert, `DATABASE_URL` verwendet die Admin-Rolle.
Das Migrationskonto muss Lesezugriff auf die Basistabellen der Sichten
und Funktionen sowie Änderungsrechte auf Adressen für die Abmeldefunktion
haben. Nach Migrationen mit neuen Sichten oder Funktionen muss das
Rechte-Skript erneut ausgeführt werden. Nach `0019_auth_passkey` ist es auch
für die Passkey-Tabellen und deren Sequenz erforderlich.
Nach `0012_published_content_views`
entzieht es der Homepage-Rolle insbesondere den direkten Zugriff auf die
News- und Berichttabellen; nach `0013_public_rankings` auch auf die
Ranglisten- und Freigabetabellen; nach `0014_public_events` auch auf die
Anlasstabelle und nach `0015_public_addresses` die direkten Lese- und
Änderungsrechte auf Adressen. Ein über `PUBLIC` oder Rollenmitgliedschaften verbleibender
direkter Zugriff führt zum Abbruch; diese Rechte müssen separat geprüft werden.
Die separaten Ranglisten-Übersichtssichten enthalten weiterhin die
Gesamtzahlen aller Ranglisten-Einträge pro Jahr, auch für nicht freigegebene
Jahre und inaktive Einträge. Die Anlassübersicht zählt ebenfalls weiterhin
unabhängig vom Status. Passwörter gehören ausschließlich in die geschützte
Umgebungskonfiguration, nicht in das SQL-Skript. Das Skript ersetzt keine
Prüfung bestehender Mitgliedschaften und `PUBLIC`-Rechte. Zugangsdaten nur
auf der Serverseite verwenden.

Die Abmeldefunktion prüft das Token nicht selbst: Das Backend prüft es vor
dem Funktionsaufruf. Wer direkt die Homepage-Datenbankrolle verwenden kann,
kann die Funktion für eine bekannte E-Mail-Adresse auch ohne Token ausführen.

Die öffentlichen Endpunkte `/parameter` und `/fiscalyear/getbyyear` liefern
weiterhin alle bisherigen Felder aus. Die zugehörigen Sichten begrenzen den
Tabellenzugriff, ändern aber nicht die öffentliche Sichtbarkeit dieser Daten.

### Passwort zurücksetzen

Backend und Admin-Frontend müssen gemeinsam aktualisiert werden: Der bisherige
Endpunkt `GET /user/newpass/{email}` antwortet mit HTTP 410. Auf der
Anmeldeseite fordert man nach der Login-Turnstile-Prüfung einen Link an; die
Antwort ist für bekannte und unbekannte Konten gleich. Nur ein bestehendes
Konto erhält eine E-Mail. Die Ausführungszeit kann sich dennoch unterscheiden.
Auch die angemeldete Benutzerverwaltung versendet einen Link statt ein Passwort.

Der Link ist 30 Minuten gültig, einmal verwendbar und enthält das Token im
URL-Fragment. Erst die Bestätigung mit einem neuen Passwort ändert das Passwort,
widerruft alle bisherigen Zugangstokens und andere Reset-Links des Kontos;
die Zwei-Faktor-Authentifizierung bleibt bestehen. Das Passwort benötigt
mindestens acht Zeichen, darf keine Leerzeichen enthalten und höchstens
72 UTF-8-Bytes lang sein. Nach dem Zurücksetzen erneut anmelden.

`PASSWORD_RESET_SECRET` muss ein separates, geheimes Zufallsgeheimnis mit
mindestens 32 Zeichen sein (z. B. `openssl rand -hex 32`).
`PASSWORD_RESET_URL` muss die absolute HTTPS-Adresse der Frontend-Seite
`/account/reset-password` sein; HTTP ist nur im Entwicklungsmodus erlaubt.
SMTP und die Login-Turnstile-Konfiguration müssen funktionieren. Reset-Tokens
werden vor dem Mailversand gespeichert; bei SMTP-Fehlern wird ein Fehler
ausgegeben, und der nicht zugestellte Token läuft nach 30 Minuten ab.
Nach dem Upgrade auf `0016_password_reset` das Rechte-Skript erneut als
berechtigter Owner ausführen. Beim Downgrade gehen offene Reset-Links verloren;
nach Rückkehr zu einer älteren Version gelten deren Passwort-Reset-Regeln.

## Setup

```bash
python3.15 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade "pip==26.3"
pip install -r requirements-dev.txt
cp .env.example .env  # Werte ausfüllen
```

Bei bestehenden Umgebungen nach dem Update `pip uninstall python-jose ecdsa` ausführen.
Eine Umgebung mit Python 3.13 oder 3.14 muss mit Python 3.15 neu erstellt werden.
Diese nicht mehr benötigten Pakete werden durch `pip install -r requirements-dev.txt`
nicht automatisch entfernt. Eine neu erstellte `.venv` vermeidet auch
zurückgebliebene transitive Abhängigkeiten wie `rsa` und `pyasn1`.
Bestehende HS256-Tokens bleiben mit demselben `JWT_SECRET` gültig.

Gemeinsame Abhängigkeiten sind mit dem Keller-Backend angeglichen.
Cryptography bleibt bei 50.0.2, da die aktuelle stabile FastAPI-Mail-Version
Cryptography 51 ausschliesst. MFA-Schlüssel und bestehende Passwort-Hashes bleiben unverändert.
Die isolierten MFA-/Turnstile-Tests wurden auf Python 3.15.2 validiert;
die vollständigen API-Tests benötigen weiterhin die konfigurierte Testdatenbank.

Die JWT-Kompatibilitätstests benötigen keine Datenbankverbindung:

```bash
python -m pytest tests/test_auth.py -k jwt
```

## Starten

```bash
uvicorn app.main:app --reload
```

Swagger UI: <http://localhost:3002/api>

## Anmeldung mit Zwei-Faktor-Authentifizierung

Vor dem Rollout `alembic upgrade head` ausführen und Backend und
Verwaltungs-Frontend gemeinsam aktualisieren. Bestehende Tokens werden
ungültig; alle Benutzer müssen sich erneut anmelden. Für den Login sind
`CLOUDFLARE_LOGIN_SITEKEY`, `CLOUDFLARE_LOGIN_SECRET` und
`CLOUDFLARE_LOGIN_HOSTNAME` erforderlich. Der Hostname muss dem von
Cloudflare zurückgegebenen Hostnamen des Verwaltungs-Frontends entsprechen.
Der Site Key ist öffentlich, der Secret Key gehört ausschliesslich ins Backend.

`MFA_ENCRYPTION_KEY` muss ein persistenter Fernet-Schlüssel sein:
`python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`.
Den Schlüssel separat und sicher sichern; ein Verlust macht die gespeicherten
Authenticator-Geheimnisse unbrauchbar. Ausserdem muss der bestehende
SMTP-Versand funktionieren und die E-Mail-Adresse jedes Kontos erreichbar sein.
Nach Passwort und Turnstile wird die erste Einrichtung per E-Mail bestätigt.
Den im Browser lokal erzeugten QR-Code mit der Authenticator-App scannen oder
den Schlüssel manuell eingeben und mit einem App-Code bestätigen. Der QR-Code
wird nicht über einen externen Dienst erzeugt. Die einmalig angezeigten
Wiederherstellungscodes sicher aufbewahren.

Bei explizitem `APP_ENV=development` oder `APP_ENV=test` ist 2FA deaktiviert;
Passwort und Turnstile bleiben erforderlich. `NODE_ENV=production` schliesst
diese Ausnahme aus. Entwicklungs- und Test-Tokens werden in Produktion nicht
akzeptiert. Der Testmodus darf daher nicht produktiv eingesetzt werden.
Für lokale Turnstile-Tests ein
geeignetes Cloudflare-Test-Widget und den passenden Hostnamen konfigurieren.
Ohne Konfiguration ist die Anmeldung gesperrt. Der bisherige OAuth2-
Passwort-Endpunkt `/auth/token` ist deaktiviert, da er 2FA umgehen würde.

### Turnstile liefert HTTP 200, der Login aber HTTP 400

HTTP 200 von `siteverify` bestätigt nur die erfolgreiche HTTP-Anfrage,
nicht die Sicherheitsprüfung. Bei Ablehnung protokolliert das Backend
`Turnstile verification rejected` ohne Token oder Secret:

- `success=False`: Cloudflare hat den Token abgelehnt; `error_codes`
  nennt den Grund, etwa `timeout-or-duplicate` für abgelaufene oder
  bereits verwendete Tokens. Die Sicherheitsprüfung erneut durchführen.
- `action_matches=False` bei `success=True`: Das Widget muss mit der
  Aktion `login` ausgeführt werden; Backend und Frontend gemeinsam aktualisieren.
- `hostname_matches=False` bei `success=True`: `CLOUDFLARE_LOGIN_HOSTNAME`
  muss dem Hostnamen der im Browser geöffneten Testverwaltung entsprechen,
  ohne `https://`, Port oder Pfad. Der Host muss auch im Cloudflare-Widget
  freigegeben sein; Site Key und Secret müssen zu demselben Widget gehören.

## Projektstruktur

```
app/
  core/
    config.py       # entspricht ConfigService (mit config.json + ENV)
    database.py     # SQLAlchemy Engine + Session
    security.py     # JWT + Password
    exceptions.py   # globale Exception Handler (PrismaClientExceptionFilter-Äquivalent)
  models/           # SQLAlchemy Modelle (1:1 Prisma)
  schemas/          # Pydantic Schemas (DTOs + Entities)
  routers/          # FastAPI Router (entspricht NestJS Controllern)
  services/         # Business Logic (entspricht NestJS Services)
  utils/            # Hilfsklassen (RetData, Excel/PDF Helpers, Mail)
  main.py           # App-Bootstrap, Middleware, Swagger
config.json         # 1:1 aus amc-backend übernommen
alembic/            # Migrationen
tests/              # Verschieden Tests für Routen
```

## Endpunkte

Alle Endpunkte aus `amc-backend` wurden 1:1 portiert. Auflistung der Hauptpräfixe:

| Präfix              | Modul                                              |
| ------------------- | -------------------------------------------------- |
| `/auth`             | Login / Refresh Token                              |
| `/about`, `/health` | App-Meta                                           |
| `/account`          | Konten                                             |
| `/adressen`         | Mitglieder-Adressen                                |
| `/anlaesse`         | Anlässe                                            |
| `/budget`           | Budget                                             |
| `/clubmeister`      | Clubmeisterschaft                                  |
| `/fiscalyear`       | Geschäftsjahr (inkl. Bilanz/Erfolgsrechnung Excel) |
| `/journal`          | Journal (inkl. Excel/PDF Export)                   |
| `/journal-receipt`  | Journal-Receipt-Verknüpfung                        |
| `/kegelkasse`       | Kegelkasse (inkl. Excel/PDF Export)                |
| `/kegelmeister`     | Kegelmeisterschaft                                 |
| `/meisterschaft`    | Meisterschaft                                      |
| `/parameter`        | Parameter                                          |
| `/receipt`          | Belege                                             |
| `/user`             | Benutzer                                           |
| `/files`            | Datei-Upload/Download                              |
| `/besucher`         | Sitzungsbezogene Homepage-Statistik                |

## Besucherstatistik

Backend, Homepage und Verwaltungs-Frontend gemeinsam aktualisieren und
`alembic upgrade head` ausführen (Revision `0008_besucher_statistik`).
Der bestehende Gesamtzähler bleibt erhalten; alte Besuche haben keine Details.

- `ANALYTICS_SECRET`: derselbe zufällige Schlüssel (mindestens 32 Zeichen) in
  Backend und Homepage, niemals im Browser oder im Verwaltungs-Frontend.
  Ohne Schlüssel ist die neue Erfassung deaktiviert und wird im Log gemeldet.
- `GEOIP_COUNTRY_DB`: Backend-Pfad zu einer lokalen GeoIP-Country-MMDB-Datei.
  Sie muss separat beschafft, lesbar eingebunden und regelmäßig aktualisiert
  werden. Es werden keine Besucher-IPs an einen externen GeoIP-Dienst gesendet.
  Ohne Datei ist das Land „Unbekannt“; ein konfigurierter ungültiger Pfad
  verhindert den Start.
- `POST /besucher/aufruf` und `/besucher/aktivitaet` verlangen den
  serverseitigen Header `X-Analytics-Key`.
- `GET /besucher/statistik?von=YYYY-MM-DD&bis=YYYY-MM-DD` verlangt Login
  mit Rolle `user` oder `admin`. Zeitraum: 1–365 Tage innerhalb der
  vergangenen 365 Tage, inklusive Enddatum,
  Zeitzone Europe/Zurich; Standard: letzte 30 Tage.

Auswertungen zählen Sitzungen nach ihrem Beginn im gewählten Zeitraum, keine
eindeutig identifizierten Menschen. Seitenaufrufe gehören zu diesen Sitzungen
und werden bis zum Ende des gewählten Zeitraums berücksichtigt.
Die Dauer misst näherungsweise die Zeit zwischen erstem Aufruf und letzter
erfasster Aktivität (auch Pausen zwischen Aufrufen), nicht aktive Lesezeit.
Nicht messbare Besuche bleiben im Durchschnitt unberücksichtigt und werden
gesondert ausgewiesen. Mehrere Tabs teilen eine Sitzung; nach 30 Minuten ohne
erfasste Aktivität beginnt eine neue.

Gespeichert werden zufällige Sitzungs-/Seiten-IDs, Zeitpunkte, normalisierte
Seitenpfade, Land, Herkunftskategorie, Referrer-Hostname und grobe
Geräte-/Browserkategorien. Keine IPs, vollständigen User-Agents, Suchbegriffe,
Formularinhalte oder Query-Parameter in den Statistikdaten.
Abgelaufene Sitzungen und ihre Seitenaufrufe werden beim Start und anschließend
täglich gelöscht (365 Tage), auch wenn die neue Erfassung deaktiviert ist.
Fehler beim Löschlauf werden protokolliert und nach einer Stunde erneut versucht.
Auch vor dem nächsten Löschlauf werden abgelaufene Daten nicht ausgewertet.
Der historische Gesamtzähler wird nicht gelöscht.

Die Homepage berücksichtigt DNT/GPC und zeigt einen Hinweis zur Erfassung.
Erfassung ohne Einwilligungsdialog wurde gewünscht; Rechtsgrundlage,
Informationspflichten und bestehende Infrastruktur-/Zugriffslogs müssen
vor dem produktiven Einsatz separat geprüft werden.

### Land bleibt unbekannt

Der Speicherort allein genügt nicht: `GEOIP_COUNTRY_DB` muss auf die Datei
im **laufenden Backend** zeigen. Bei lokalem Python-Start etwa
`logs/GeoLite2-Country.mmdb` (Start aus dem Backend-Verzeichnis), im Test-Container
mit dem Logs-Mount `/usr/src/app/logs/GeoLite2-Country.mmdb`.
Ein Pfad im Container ist außerhalb des Containers normalerweise nicht vorhanden.

Beim Start protokolliert das Backend die erfolgreich geladene Datei und ihren
Datenbanktyp. Eine ASN-Datei wird mit einem expliziten Startfehler abgelehnt.
Eine erfolgreiche Länderermittlung setzt eine öffentliche Besucher-IP voraus.
`localhost`, private LAN-Adressen und Docker-interne Adressen liefern
erwartungsgemäß „Unbekannt“, keinen Backend-Fehler. Gründe für fehlende
Länderzuordnungen werden einmal pro Grund und Backend-Lauf als INFO gemeldet,
ohne die Besucher-IP in diese Meldungen aufzunehmen.

Wenn externe Besuche ebenfalls unbekannt bleiben, prüfen, ob die Homepage
die echte öffentliche Besucher-IP erhält. `ANALYTICS_TRUST_PROXY=true`
nur bei einer überprüften, vertrauenswürdigen Proxy-Konfiguration setzen,
nicht als Abkürzung für lokale Tests. Bestehende Sitzungen behalten ihr beim
ersten Aufruf ermitteltes Land; nach Korrekturen mit einer neuen Sitzung testen.

Validierung: `python -m pytest tests/test_besucher.py`.
Die Datenbanktests erstellen und entfernen ausschließlich ein eigenes,
zufällig benanntes Testschema in der konfigurierten PostgreSQL-Datenbank.

## Lizenz

UNLICENSED – siehe `LICENSE` im ursprünglichen Repository.
