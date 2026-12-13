# Vorschlag: Tabellen aus `public` in fachliche Schemas verschieben

## Ziel

Die Anwendungstabellen sollen nicht mehr im PostgreSQL-Schema `public` liegen,
sondern nach fachlichen Zuständigkeiten aufgeteilt werden. Das Schema `public`
muss dafür nicht gelöscht werden; es kann bestehen bleiben, ohne
Anwendungstabellen zu enthalten.
Die Alembic-Versionsverwaltung `public.alembic_version` bleibt als
Migrationsmetadatum in `public`; diese Tabelle ist keine Anwendungstabelle.

## Vorgeschlagene Aufteilung

| Schema          | Tabellen                                                                                 | Zweck                                                                      |
| --------------- | ---------------------------------------------------------------------------------------- | -------------------------------------------------------------------------- |
| `verwaltung`    | `adressen`, `anlaesse`, `anlass_anmeldungen`                                             | Mitglieder- und Adressverwaltung sowie Anlässe und deren Anmeldungen       |
| `meisterschaft` | `meisterschaft`, `clubmeister`, `kegelmeister`, `jahr_freigabe`                          | Resultate und Ranglisten rund um Meisterschaften                           |
| `buchhaltung`   | `account`, `budget`, `fiscalyear`, `journal`, `journal_receipt`, `receipt`, `kegelkasse` | Konten, Geschäftsjahre, Buchungen, Belege und Kegelkasse                   |
| `system`        | `user`, `sessions`, `auth_mfa`, `parameter`                                              | Anmeldung, Sitzungen, MFA und technische beziehungsweise globale Parameter |
| `website`       | `news`, `berichte`, `kontakte`, `besucher_zaehler`, `besucher_sitzung`, `besucher_seite` | Öffentliche Inhalte, Kontaktanfragen und Website-Statistik                 |

Im aktuellen Vorschlag ist `website` als eigenes Schema vorgesehen. Falls die
Aufteilung zunächst kleiner bleiben soll, können diese Tabellen stattdessen
vorerst in `verwaltung` verbleiben.

## Zu berücksichtigende Beziehungen

Beim Verschieben müssen Fremdschlüssel über Schema-Grenzen hinweg angepasst
werden. Beispiele:

- `meisterschaft` verweist auf `verwaltung.adressen` und `verwaltung.anlaesse`.
- `anlass_anmeldungen` verweist auf `verwaltung.anlaesse` und
  `verwaltung.adressen`.
- `buchhaltung.kegelkasse` verweist auf `buchhaltung.journal` und
  `system.user`.
- `system.sessions` verweist auf `system.user`.

Die tatsächlichen Fremdschlüssel und Beziehungen sollten vor der Migration
vollständig geprüft werden.

## Technische Punkte für die Umsetzung

- Die Tabellenmodelle müssen ihr jeweiliges Schema explizit deklarieren.
- Schemaübergreifende Fremdschlüssel müssen schemaqualifiziert werden.
- Die Migration muss die Zielschemata anlegen und Tabellen, Constraints,
  Indizes sowie Sequenzen sicher verschieben beziehungsweise neu zuordnen.
- Alembic muss die Schemas bei Migrationen und gegebenenfalls beim
  Autogenerieren berücksichtigen.
- Rollen und Berechtigungen sollten pro Schema festgelegt werden; insbesondere
  sind Mitgliederdaten und Authentifizierungsdaten zu schützen.
- Die aktuelle DB-Verbindung verwendet `search_path` für ein einzelnes Schema.
  Diese Konfiguration allein reicht für mehrere Schemas nicht aus. Es ist zu
  entscheiden, ob Tabellen explizit schemaqualifiziert werden oder ein
  gemeinsamer `search_path` verwendet wird.
- Bestehende Daten müssen erhalten bleiben. Die Umstellung sollte zunächst in
  einer nicht-produktiven Umgebung getestet und mit Backup sowie
  Rückfallmöglichkeit ausgeführt werden.

## Rechte der Homepage-Rolle (`amc_homepage`)

Abgeleitet aus den öffentlichen API-Endpunkten in `public.py`,
`besucher.py` und dem tokenbasierten Abmeldelink in `adressen.py`. Gemeint sind
die Rechte der serverseitigen Backend-Verbindung, nicht direkte
Datenbankzugriffe des Browsers.

| Schema.Tabelle | Benötigte Rechte für öffentliche Aufrufe | Verwendung |
| --- | --- | --- |
| `website.oeffentliche_news` | `SELECT` | Veröffentlichte News ausliefern |
| `website.oeffentliche_berichte` | `SELECT` | Veröffentlichte Berichte ausliefern |
| `website.oeffentliche_agenda` | `SELECT` | Aktuelle, freigegebene Agenda ohne Nachkegeln ausliefern |
| `website.anlass_fuer_anmeldung` | `SELECT` | Aktuellen, freigegebenen Anlass vor einer Anmeldung prüfen |
| `website.anlaesse_uebersicht(date,date,date)` | `EXECUTE` | Aggregierte Anlasszahlen für die Übersicht lesen |
| `verwaltung.anlass_anmeldungen` | `SELECT`, `INSERT` | Doppelte Anmeldung prüfen und neue Anmeldung speichern |
| `website.adresse_fuer_anmeldung(text,text,text)` | `EXECUTE` | ID eines passenden Mitglieds für eine Anmeldung ermitteln |
| `website.adressen_abmelden(text,timestamptz)` | `EXECUTE` | E-Mail-Adressen vom Massenversand abmelden |
| `website.oeffentliche_jahre` | `SELECT` | Freigegebene Meisterschaftsjahre prüfen |
| `website.oeffentliche_clubmeister` | `SELECT` | Freigegebene Clubmeister-Rangliste ausliefern |
| `website.oeffentliche_kegelmeister` | `SELECT` | Freigegebene Kegelmeister-Rangliste ausliefern |
| `website.clubmeister_uebersicht`, `website.kegelmeister_uebersicht` | `SELECT` | Gesamtzahl der Ranglisten-Einträge je Jahr für die öffentlichen Übersichten |
| `website.besucher_zaehler` | `SELECT`, `UPDATE`, `INSERT` | Zählerstand anzeigen und erhöhen; Zähler bei Bedarf initialisieren |
| `website.kontakte` | `INSERT`; gegebenenfalls `SELECT` auf `id` für `RETURNING` | Kontaktanfragen aus dem Formular speichern |
| `website.besucher_sitzung` | `SELECT`, `INSERT`, `UPDATE`; `DELETE` nur für die Aufbewahrungsbereinigung | Besuchersitzungen erfassen, aktualisieren und abgelaufene Daten bereinigen |
| `website.besucher_seite` | `SELECT`, `INSERT` | Seitenaufrufe erfassen und doppelte Aufrufe erkennen |
| `website.oeffentliche_parameter` | `SELECT` | Bisher öffentlich ausgegebene Parameterfelder über eine View lesen |
| `website.oeffentliche_geschaeftsjahre` | `SELECT` | Bisher öffentlich ausgegebene Geschäftsjahrfelder über eine View lesen |
| `website.adressen_uebersicht(date)` | `EXECUTE` | Nur aggregierte Adresszahlen über eine Funktion lesen |
| `website.passwort_reset_anfordern(text,text)` | `EXECUTE` | Reset-Token-Digest für ein vorhandenes Benutzerkonto speichern |

Für `anlass_anmeldungen` und `kontakte` benötigt die Rolle zusätzlich
`USAGE` auf den zugehörigen ID-Sequenzen, sofern diese Tabellen ihre IDs über
Sequenzen erzeugen. `besucher_zaehler` wird mit einer festen ID initialisiert;
die Besuchersitzungen und Seitenaufrufe verwenden UUIDs.

### Einschränkungen und notwendige Anpassungen

- Die Mitgliedszuordnung gibt bei Übereinstimmung von Name, Vorname und
  E-Mail nur eine ID zurück. Die Funktion kann mit bekannten oder erratenen
  Angaben aufgerufen werden; sie ist kein Schutz gegen gezieltes Abfragen.
  Auch bei der Duplikatsprüfung wird nur die ID gelesen.
- Der Abmeldelink prüft das Token im Backend; die Datenbankfunktion ändert nur
  Abmeldestatus und Änderungszeitpunkt und gibt die Anzahl zurück. Wer die
  Homepage-Datenbankrolle direkt verwenden kann, kann die Funktion für eine
  bekannte E-Mail-Adresse ohne Token ausführen.
- Öffentliche News und Berichte lesen nur veröffentlichte Zeilen über
  Datenbank-Views. Ranglisten-Views enthalten nur aktive Einträge
  freigegebener Jahre und kürzen Nachnamen bereits in der Datenbank.
  Separate Übersichtssichten stellen weiterhin Gesamtzahlen für **alle**
  Einträge je Jahr bereit, auch ohne Freigabe und bei inaktivem Status.
  Die Agenda ist ebenfalls datenbankseitig nach Datum, Status und Nachkegeln
  gefiltert. Die gesonderte Anmeldungssicht enthält zur Beibehaltung des
  bisherigen Verhaltens auch freigegebenes Nachkegeln und liefert nur
  die für die Anmeldung benötigten Felder. Die Anlassübersicht zählt weiterhin
  unabhängig vom Status.
- Besuchersitzungen werden als vollständige ORM-Objekte geladen. Die Homepage-
  Rolle hat dafür die benötigten Lese- und Schreibrechte.
- Die Aufbewahrungsbereinigung der Besuchersitzungen läuft als Hintergrundjob
  über eine eigene Admin-Session; die Homepage-Rolle darf sie nicht löschen.

Die Homepage-Rolle sollte keine Rechte auf `buchhaltung` und keine
Leserechte auf `system.user`, `system.sessions` oder `system.auth_mfa`
erhalten. Administratorische News-/Berichtspflege und das Lesen/Löschen von
Kontaktanfragen bleiben der Admin-Rolle vorbehalten.

### Öffentliche Endpunkte vor der Rollenumschaltung prüfen

Die Auswahl der DB-Rolle darf nicht nur anhand des Router-Präfixes erfolgen.
Einige Übersichts-Endpunkte in Admin-Routern haben keine `CurrentUser`-
Dependency, etwa `/adressen/overview`, `/anlaesse/overview` und
`/clubmeister/overview`. Diese und die Kegelmeister-Übersicht verwenden die
Homepage-Session. Die Adressübersicht liest nur aggregierte Zahlen über eine
Funktion. Öffentliche Endpunkte müssen ausdrücklich mit eingeschränkten
Rechten betreibbar sein oder eine Authentifizierung verlangen.
`/clubmeister/calcmeister` löscht und berechnet die Clubmeister-Einträge des
gewählten Jahres neu und verlangt daher eine Anmeldung. Er verwendet die
Admin-Verbindung.
Tests kennzeichnen auch `/kegelmeister/overview` als öffentlich. Zudem sind
`GET /parameter` und `GET /fiscalyear/getbyyear` ohne Anmeldung erreichbar.
Sie nutzen öffentliche Sichten statt direkter Tabellenrechte. Die Sichten
geben weiterhin **alle bisherigen Antwortfelder** frei; insbesondere bleiben
alle Parameterwerte öffentlich abrufbar.

Der frühere öffentliche `GET /user/newpass/{email}` ist deaktiviert (HTTP 410).
Die öffentliche Reset-Anforderung verwendet eine eingeschränkte Funktion,
die Bestätigung mit einmaligem Token die Admin-Verbindung. Die Homepage-Rolle
erhält keine direkten Rechte auf `system.user` oder `system.password_reset`.

## Abgestimmter Umsetzungsplan

Es werden zwei **Laufzeitrollen** eingeführt: `amc_homepage` für öffentliche
Funktionen und `amc_admin` für Verwaltung und Authentifizierung. Das
Migrationskonto wird separat und nur für administrative Arbeiten verwendet.
Die fünf Schemas aus der Tabelle oben werden angelegt; bestehende Tabellen
werden verschoben, nicht neu erstellt.

1. **Bestand und Zugriffspfade:** Tabellen, Sequenzen, Views, Funktionen,
   bestehende Berechtigungen und Alembic-Stand erfassen. Sämtliche Endpunkte
   einschließlich öffentlicher Endpunkte außerhalb von `/public` und
   Sonderfällen wie Login, MFA und E-Mail-Abmeldung klassifizieren.
2. **Migration:** Ein Backup erstellen und den Vorgang auf einer isolierten
   Datenbankkopie proben. Eine neue manuelle Alembic-Revision legt die Schemas
   an und verschiebt die Tabellen mit `ALTER TABLE ... SET SCHEMA`.
   Daten, IDs, Constraints, Indizes, Fremdschlüssel, Sequenzen und Defaults
   anschließend überprüfen. Den Standort der Alembic-Versionstabelle und die
   bestehende Prisma-/Alembic-Historie berücksichtigen.
3. **Modelle und SQL:** SQLAlchemy-Modelle und Fremdschlüssel explizit
   schemaqualifizieren, bestehende Constraints erhalten und direkte
   SQL-Abfragen, Alembic und Tests anpassen.
4. **Rollen:** Berechtigungen nach dem Minimalprinzip vergeben; bestehende
   Rechte über `PUBLIC` und Rollenmitgliedschaften berücksichtigen. Schema-
   und Sequenzrechte sowie zusätzliche Leserechte für `INSERT ... RETURNING`
   anhand der tatsächlich ausgeführten SQL-Abfragen prüfen.
5. **DB-Verbindungen und Endpunkte:** Zwei getrennte Engines und Session-
   Factories mit eigenen Zugangsdaten einführen. Die Rolle wird serverseitig
   explizit pro Zugriff gewählt; der Browser entscheidet nicht darüber.
   Commit vor der HTTP-Antwort und Rollback bei Fehlern beibehalten.
   Authentifizierung, MFA, Parameter-Cache und Hintergrundjobs ausdrücklich
   zuordnen. Öffentliche und administrative Endpunkte absichern, ohne
   bestehende öffentliche Funktionen versehentlich abzuschalten.
6. **Öffentliche Abfragen:** Nur benötigte Spalten und freigegebene Datensätze
   lesen. Automatisch geladene ORM-Beziehungen vermeiden; bei Bedarf eng
   begrenzte Views oder Funktionen einsetzen und deren Berechtigungen prüfen.
   Insbesondere Mitgliedszuordnung und E-Mail-Abmeldung schützen.
7. **Verifikation:** Auf einer isolierten PostgreSQL-Datenbank die Migration
   und Rückmigration, Datenerhalt und neue Inserts testen. Mit beiden echten
   Rollen öffentliche und administrative Funktionen sowie Login/MFA,
   Transaktionen und Hintergrundjobs prüfen. Negative Berechtigungstests
   stellen sicher, dass Homepage-Zugriffe auf Buchhaltung, Benutzer und MFA
   abgewiesen werden. Bestehende Test-Fixtures auf mehrere Schemas anpassen.
8. **Rollout:** Wartungsfenster, getestetes Backup, Migration, Backend-Update,
   Funktions- und Rechteprüfung, erst danach Freigabe. Bei Fehlern vor
   Freigabe zurückrollen; nach neuen Schreibzugriffen vor einem Restore den
   Datenerhalt gesondert beurteilen.

Beide Zugangsdaten liegen bei einer gemeinsamen Anwendung im selben Prozess.
Die Rollen begrenzen einzelne Datenbankzugriffe, schützen aber nicht vor einer
vollständigen Kompromittierung dieses Prozesses.

### Entscheidungen zur öffentlichen Erreichbarkeit

Die bisher öffentlichen Verwaltungsabfragen bleiben öffentlich und ihre
DB-Zugriffe werden gezielt begrenzt. Die schreibende Neuberechnung der
Clubmeisterschaft erfordert auf ausdrücklichen Wunsch eine Anmeldung. Das
öffentliche Zurücksetzen des Passworts bleibt ebenfalls erhalten und soll als
separater Sonderfall abgesichert werden; die Homepage-Rolle erhält keinen
allgemeinen Zugriff auf `system.user`.

### Stand der Umsetzung

- Die Modelle und ihre Fremdschlüssel sind schemaqualifiziert. Die manuelle
  Alembic-Revision `0010_fachliche_schemas` verschiebt die Tabellen; bei einem
  Downgrade bleiben die Schemas bestehen.
- Öffentliche Abfragen und die E-Mail-Abmeldung wurden für eingeschränkte
  Zugriffe vorbereitet.
- Die getrennten Session-Factories und expliziten Dependencies sind für
  `/public`, die öffentliche Besuchererfassung, die E-Mail-Abmeldung und die
  öffentlichen Übersichten für Adressen, Anlässe, Clubmeister und Kegelmeister
  vorbereitet. Im Modus `single` bleibt die bisherige Verbindung erhalten.
  `DATABASE_ROLE_MODE=dual` verwendet zusätzlich `HOMEPAGE_DATABASE_URL`.
  Vor dem produktiven Einsatz ist der Ablauf im
  [Docker-README](../README.docker.md#synology-migration-von-revision-0009-auf-0018)
  auf einer isolierten Produktionskopie zu proben.
- Die Revision `0011_public_views` stellt die öffentlichen Parameter- und
  Geschäftsjahrdaten sowie aggregierte Adresszahlen bereit. Sie muss nach der
  lokalen Revision `0010_fachliche_schemas` ausgeführt werden. Anschließend
  muss ein berechtigtes Migrationskonto das aktualisierte Rechte-Skript erneut
  ausführen; ohne diese zusätzlichen Rechte können die Laufzeitrollen die
  neuen Sichten beziehungsweise die Funktion nicht verwenden.
- Die Revision `0012_published_content_views` ergänzt Sichten für
  veröffentlichte News und Berichte. Nach ihrer Ausführung muss das
  aktualisierte Rechte-Skript erneut als berechtigter Owner ausgeführt
  werden. Erst dieses Skript entzieht der Homepage-Rolle ihre bisherigen
  direkten Leserechte auf die beiden Tabellen und prüft auf verbleibende
  Zugriffe etwa durch `PUBLIC`. Bei einem Downgrade müssen für eine alte
  Backend-Version auch die vorherigen Tabellenrechte wiederhergestellt werden.
- Die Revision `0013_public_rankings` ergänzt Sichten für freigegebene
  Ranglisten und deren Gesamtzahlen. Nach der Migration muss der berechtigte
  Owner das aktualisierte Rechte-Skript erneut ausführen. Erst das Skript
  entzieht die bisherigen direkten Leserechte auf die Ranglisten- und
  Freigabetabellen. Bei einem Downgrade müssen für eine alte Backend-Version
  auch die vorherigen Tabellenrechte wiederhergestellt werden.
- Die Revision `0014_public_events` ergänzt getrennte Sichten für Agenda und
  Anmeldung sowie eine Aggregatfunktion für die Anlassübersicht. Nach der
  Migration muss der berechtigte Owner das aktualisierte Rechte-Skript erneut
  ausführen. Erst das Skript entzieht die direkten Leserechte auf die
  Anlasstabelle. Bei einem Downgrade müssen für eine alte Backend-Version
  auch die vorherigen Tabellenrechte wiederhergestellt werden.
- Die Revision `0015_public_addresses` ergänzt Funktionen für
  Mitgliedszuordnung und Abmeldung. Der Funktionseigentümer benötigt Lese-
  beziehungsweise Änderungsrechte auf Adressen. Nach der Migration muss der
  berechtigte Owner das aktualisierte Rechte-Skript erneut ausführen. Erst
  dieses entzieht die direkten Lese- und Änderungsrechte der Homepage-Rolle.
  Bei einem Downgrade müssen die vorherigen Tabellenrechte wiederhergestellt
  werden.
- Die Revision `0016_password_reset` ergänzt Reset-Tokens und
  `system.user.session_version`. Die Homepage-Rolle darf nur die
  Anforderungsfunktion ausführen; sie erhält das Token nicht aus der Datenbank.
  Ein vom Backend geheim gehaltener HMAC-Schlüssel verhindert die Bestätigung
  selbst gewählter Datenbank-Digests. Der Bestätigungsendpunkt verwendet eine
  Admin-Session und prüft das einmalige, zeitlich begrenzte Token. Nach
  erfolgreicher Änderung werden alle alten Zugangstokens und Reset-Links des
  Kontos ungültig; MFA bleibt erhalten. Der Anforderungsendpunkt verlangt
  Turnstile und gibt eine generische Antwort, ist aber nicht timing-sicher.
  Ein direkter Inhaber der Homepage-Rolle kann die Funktion ohne Turnstile
  ausführen und damit unbrauchbare Token-Einträge anlegen.
- Backend und Admin-Frontend gemeinsam ausrollen. Vorher Backup und Test auf
  einer Kopie, `PASSWORD_RESET_SECRET`, `PASSWORD_RESET_URL`, SMTP und
  Login-Turnstile konfigurieren. Anschliessend Migration bis `head` und das
  aktuelle Rechte-Skript mit dem berechtigten Owner ausführen. Der bisherige
  Reset-Endpunkt funktioniert danach nicht mehr. Die Zugangsdaten beider
  Rollen liegen im selben Prozess; das Rollenmodell schützt nicht gegen dessen
  vollständige Kompromittierung. Downgrade entfernt ausstehende Reset-Links.
- Die schreibende Neuberechnung `/clubmeister/calcmeister` ist jetzt wie die
  Kegelmeister-Neuberechnung nur mit Anmeldung erreichbar. Die öffentliche
  Anzeige freigegebener Ranglisten bleibt unverändert.
- `scripts/grant_database_roles.sql` vergibt vorgeschlagene Rechte an bereits
  existierende Rollen. Laut Rückmeldung wurden die Rollen lokal angelegt und
  berechtigt. Die Rollen und Passwörter werden separat verwaltet; bestehende
  Rechte über `PUBLIC` und weitere Rollenmitgliedschaften sind vor der
  Verwendung gesondert zu prüfen.
- Die zeitgesteuerte Bereinigung und der Parameter-Cache verwenden weiterhin
  die Admin-Verbindung. Vor produktivem Rollenbetrieb bleiben eine Prüfung
  der Rechte und ein Test der Gesamtanwendung in der Zielumgebung erforderlich.
- Ein isolierter PostgreSQL-Test mit beiden Laufzeitrollen prüft über die
  tatsächliche HTTP-Middleware die Rollenauswahl, MFA-Anmeldung und den
  Passwort-Reset einschliesslich Widerruf des bisherigen Zugangstokens.
  Weitere HTTP-Tests prüfen öffentliche Abfragen und administrative
  Schreibzugriffe im Dual-Modus. Diese Tests ersetzen keine Prüfung der
  konkreten lokalen beziehungsweise produktiven Datenbank und Konfiguration.
- Laut Rückmeldung wurde die lokale Datenbank bis einschließlich
  `0012_published_content_views` angepasst. Der lokale Stand der Revisionen
  `0013_public_rankings` und `0014_public_events` ist nicht gesondert bestätigt.
  `0015_public_addresses` und `0016_password_reset` wurden nur in einer
  isolierten Testdatenbank geprüft;
  lokale und produktive Systeme müssen separat migriert und geprüft werden.
