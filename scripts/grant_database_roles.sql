-- Run after alembic upgrade head as postgres/the object owner.
-- Container command: python -m scripts.database_roles grant
-- Follow with: python -m scripts.database_roles verify
-- Existing inherited and PUBLIC privileges must be audited independently.
BEGIN;

DO $$
DECLARE
    r record;
BEGIN
    IF (SELECT count(*) FROM public.alembic_version) <> 1
       OR NOT EXISTS (
           SELECT 1 FROM public.alembic_version WHERE version_num = '0019_auth_passkey'
       ) THEN
        RAISE EXCEPTION 'Migrate to 0019_auth_passkey before granting runtime privileges';
    END IF;
    FOR r IN
        SELECT rolname, rolsuper, rolcreatedb, rolcreaterole, rolbypassrls, rolcanlogin
        FROM pg_roles WHERE rolname IN ('amc_admin', 'amc_homepage')
    LOOP
        IF r.rolsuper OR r.rolcreatedb OR r.rolcreaterole OR r.rolbypassrls OR NOT r.rolcanlogin THEN
            RAISE EXCEPTION 'Role % must be LOGIN without elevated privileges', r.rolname;
        END IF;
    END LOOP;
    IF (SELECT count(*) FROM pg_roles WHERE rolname IN ('amc_admin', 'amc_homepage')) <> 2 THEN
        RAISE EXCEPTION 'Create amc_admin and amc_homepage before applying grants';
    END IF;
    IF EXISTS (
        SELECT 1 FROM pg_auth_members membership
        JOIN pg_roles member_role ON member_role.oid = membership.member
        WHERE member_role.rolname IN ('amc_admin', 'amc_homepage')
    ) THEN
        RAISE EXCEPTION 'Runtime roles must not inherit other roles';
    END IF;
    IF EXISTS (
        SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_roles owner_role ON owner_role.oid = c.relowner
        WHERE n.nspname IN ('verwaltung', 'meisterschaft', 'buchhaltung', 'system', 'website')
          AND owner_role.rolname IN ('amc_admin', 'amc_homepage')
    ) THEN
        RAISE EXCEPTION 'Runtime roles must not own application objects';
    END IF;
    IF EXISTS (
        SELECT 1 FROM pg_namespace n JOIN pg_roles owner_role ON owner_role.oid = n.nspowner
        WHERE n.nspname IN ('verwaltung', 'meisterschaft', 'buchhaltung', 'system', 'website')
          AND owner_role.rolname IN ('amc_admin', 'amc_homepage')
    ) THEN
        RAISE EXCEPTION 'Runtime roles must not own application schemas';
    END IF;
    IF EXISTS (
        SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname IN ('buchhaltung', 'system') AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
          AND (has_any_column_privilege('amc_homepage', c.oid, 'SELECT,INSERT,UPDATE')
               OR has_table_privilege('amc_homepage', c.oid, 'DELETE'))
    ) THEN
        RAISE EXCEPTION 'Homepage role already has access to a private table';
    END IF;
END $$;

DO $$
BEGIN
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO amc_admin, amc_homepage', current_database());
END $$;

GRANT USAGE ON SCHEMA verwaltung, meisterschaft, buchhaltung, system, website TO amc_admin;
GRANT SELECT, INSERT, UPDATE, DELETE ON
    verwaltung.adressen, verwaltung.anlaesse, verwaltung.anlass_anmeldungen,
    meisterschaft.meisterschaft, meisterschaft.clubmeister, meisterschaft.kegelmeister, meisterschaft.jahr_freigabe,
    buchhaltung.account, buchhaltung.budget, buchhaltung.fiscalyear, buchhaltung.journal,
    buchhaltung.journal_receipt, buchhaltung.receipt, buchhaltung.kegelkasse,
    system."user", system.sessions, system.auth_mfa, system.parameter, system.password_reset,
    system.auth_passkey, system.auth_passkey_challenge,
    website.news, website.berichte, website.kontakte, website.besucher_zaehler,
    website.besucher_sitzung, website.besucher_seite
TO amc_admin;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA verwaltung, meisterschaft, buchhaltung, system, website TO amc_admin;

GRANT USAGE ON SCHEMA verwaltung, meisterschaft, website TO amc_homepage;
REVOKE SELECT ON website.news, website.berichte FROM amc_homepage;
REVOKE SELECT (id, titel, text, bild, datum, publiziert, "createdAt", "updatedAt")
    ON website.news FROM amc_homepage;
REVOKE SELECT (id, titel, text, datei, datum, publiziert, "createdAt", "updatedAt")
    ON website.berichte FROM amc_homepage;
DO $$
BEGIN
    IF has_any_column_privilege('amc_homepage', 'website.news', 'SELECT')
       OR has_any_column_privilege('amc_homepage', 'website.berichte', 'SELECT') THEN
        RAISE EXCEPTION 'Homepage role still has direct access to news or berichte; check PUBLIC and inherited privileges';
    END IF;
END $$;
REVOKE SELECT ON verwaltung.anlaesse FROM amc_homepage;
REVOKE SELECT (id, datum, name, beschreibung, punkte, istkegeln, istsamanlass, nachkegeln, istmotorrad,
               gaeste, anlaesseid, "createdAt", "updatedAt", status, longname, zeit_von, zeit_bis, ort)
    ON verwaltung.anlaesse FROM amc_homepage;
DO $$
BEGIN
    IF has_any_column_privilege('amc_homepage', 'verwaltung.anlaesse', 'SELECT') THEN
        RAISE EXCEPTION 'Homepage role still has direct access to events; check PUBLIC and inherited privileges';
    END IF;
END $$;
REVOKE SELECT, UPDATE ON verwaltung.adressen FROM amc_homepage;
REVOKE SELECT (id, name, vorname, email) ON verwaltung.adressen FROM amc_homepage;
REVOKE UPDATE (unsubscribe, "updatedAt") ON verwaltung.adressen FROM amc_homepage;
DO $$
BEGIN
    IF has_any_column_privilege('amc_homepage', 'verwaltung.adressen', 'SELECT')
       OR has_any_column_privilege('amc_homepage', 'verwaltung.adressen', 'UPDATE') THEN
        RAISE EXCEPTION 'Homepage role still has direct access to addresses; check PUBLIC and inherited privileges';
    END IF;
END $$;
GRANT SELECT (id, anlassid, email), INSERT ON verwaltung.anlass_anmeldungen TO amc_homepage;
REVOKE SELECT ON meisterschaft.jahr_freigabe, meisterschaft.clubmeister, meisterschaft.kegelmeister FROM amc_homepage;
REVOKE SELECT (id, jahr, clubmeister, kegelmeister, "createdAt", "updatedAt")
    ON meisterschaft.jahr_freigabe FROM amc_homepage;
REVOKE SELECT (id, jahr, rang, vorname, nachname, mitgliedid, punkte, anlaesse, werbungen, mitglieddauer,
               "createdAt", "updatedAt", status)
    ON meisterschaft.clubmeister FROM amc_homepage;
REVOKE SELECT (id, jahr, rang, vorname, nachname, mitgliedid, punkte, anlaesse, babeli, "createdAt", "updatedAt", status)
    ON meisterschaft.kegelmeister FROM amc_homepage;
DO $$
BEGIN
    IF has_any_column_privilege('amc_homepage', 'meisterschaft.jahr_freigabe', 'SELECT')
       OR has_any_column_privilege('amc_homepage', 'meisterschaft.clubmeister', 'SELECT')
       OR has_any_column_privilege('amc_homepage', 'meisterschaft.kegelmeister', 'SELECT') THEN
        RAISE EXCEPTION 'Homepage role still has direct access to ranking tables; check PUBLIC and inherited privileges';
    END IF;
END $$;
GRANT SELECT, INSERT, UPDATE ON website.besucher_zaehler, website.besucher_sitzung TO amc_homepage;
GRANT SELECT, INSERT ON website.besucher_seite TO amc_homepage;
GRANT SELECT (id), INSERT ON website.kontakte TO amc_homepage;
GRANT SELECT ON website.oeffentliche_parameter, website.oeffentliche_geschaeftsjahre TO amc_admin, amc_homepage;
GRANT SELECT ON website.oeffentliche_news, website.oeffentliche_berichte TO amc_admin, amc_homepage;
GRANT SELECT ON website.oeffentliche_jahre, website.oeffentliche_clubmeister, website.oeffentliche_kegelmeister,
    website.clubmeister_uebersicht, website.kegelmeister_uebersicht TO amc_admin, amc_homepage;
GRANT SELECT ON website.oeffentliche_agenda, website.anlass_fuer_anmeldung TO amc_admin, amc_homepage;
GRANT EXECUTE ON FUNCTION website.adressen_uebersicht(date) TO amc_admin, amc_homepage;
GRANT EXECUTE ON FUNCTION website.anlaesse_uebersicht(date, date, date) TO amc_admin, amc_homepage;
GRANT EXECUTE ON FUNCTION website.adresse_fuer_anmeldung(text, text, text) TO amc_admin, amc_homepage;
GRANT EXECUTE ON FUNCTION website.adressen_abmelden(text, timestamptz) TO amc_admin, amc_homepage;
GRANT EXECUTE ON FUNCTION website.passwort_reset_anfordern(text, text) TO amc_admin, amc_homepage;

DO $$
DECLARE
    seq text;
BEGIN
    FOR seq IN
        SELECT pg_get_serial_sequence(t.table_name, 'id')
        FROM (VALUES ('verwaltung.anlass_anmeldungen'), ('website.kontakte')) AS t(table_name)
    LOOP
        IF seq IS NOT NULL THEN
            EXECUTE format('GRANT USAGE ON SEQUENCE %s TO amc_homepage', seq::regclass);
        END IF;
    END LOOP;
END $$;

COMMIT;
