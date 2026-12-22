-- Read-only deployment checks after migration and grant_database_roles.sql.
-- An exception must block the rollout; no application data is read or changed.
BEGIN READ ONLY;

DO $$
DECLARE
    r record;
BEGIN
    IF (SELECT count(*) FROM public.alembic_version) <> 1
       OR NOT EXISTS (
           SELECT 1 FROM public.alembic_version WHERE version_num = '0019_auth_passkey'
       ) THEN
        RAISE EXCEPTION 'Expected Alembic revision 0019_auth_passkey';
    END IF;
    IF to_regclass('system.auth_passkey') IS NULL OR to_regclass('system.auth_passkey_challenge') IS NULL THEN
        RAISE EXCEPTION 'Passkey tables are missing';
    END IF;
    IF (SELECT count(*) FROM pg_roles WHERE rolname IN ('amc_admin', 'amc_homepage')) <> 2 THEN
        RAISE EXCEPTION 'Both runtime roles must exist';
    END IF;
    IF EXISTS (
        SELECT 1 FROM pg_roles
        WHERE rolname IN ('amc_admin', 'amc_homepage')
          AND (rolsuper OR rolcreatedb OR rolcreaterole OR rolbypassrls OR NOT rolcanlogin)
    ) OR EXISTS (
        SELECT 1 FROM pg_auth_members m JOIN pg_roles member_role ON member_role.oid = m.member
        WHERE member_role.rolname IN ('amc_admin', 'amc_homepage')
    ) THEN
        RAISE EXCEPTION 'Runtime roles must be unprivileged LOGIN roles without memberships';
    END IF;
    FOR r IN
        SELECT roles.role_name, schemas.schema_name
        FROM (VALUES ('amc_admin'), ('amc_homepage')) roles(role_name)
        CROSS JOIN (VALUES ('verwaltung'), ('meisterschaft'), ('website')) schemas(schema_name)
    LOOP
        IF NOT has_database_privilege(r.role_name, current_database(), 'CONNECT')
           OR NOT has_schema_privilege(r.role_name, r.schema_name, 'USAGE') THEN
            RAISE EXCEPTION 'Missing CONNECT/schema USAGE for % on %', r.role_name, r.schema_name;
        END IF;
    END LOOP;
    FOR r IN
        SELECT n.nspname, c.relname, c.oid, c.relkind, owner_role.rolname AS owner_name
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_roles owner_role ON owner_role.oid = c.relowner
        WHERE n.nspname IN ('verwaltung', 'meisterschaft', 'buchhaltung', 'system', 'website')
          AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
    LOOP
        IF r.owner_name IN ('amc_admin', 'amc_homepage') THEN
            RAISE EXCEPTION 'Runtime role owns %.%', r.nspname, r.relname;
        END IF;
        IF NOT has_schema_privilege('amc_admin', r.nspname, 'USAGE')
           OR NOT has_table_privilege('amc_admin', r.oid, 'SELECT') THEN
            RAISE EXCEPTION 'Admin role cannot read %.%', r.nspname, r.relname;
        END IF;
        IF r.relkind IN ('r', 'p') AND (
            NOT has_table_privilege('amc_admin', r.oid, 'INSERT')
            OR NOT has_table_privilege('amc_admin', r.oid, 'UPDATE')
            OR NOT has_table_privilege('amc_admin', r.oid, 'DELETE')
        ) THEN
            RAISE EXCEPTION 'Admin role cannot write %.%', r.nspname, r.relname;
        END IF;
        IF has_table_privilege('amc_homepage', r.oid, 'DELETE,TRUNCATE,TRIGGER')
           OR has_any_column_privilege('amc_homepage', r.oid, 'REFERENCES')
           OR (r.relname NOT IN ('besucher_zaehler', 'besucher_sitzung')
               AND has_any_column_privilege('amc_homepage', r.oid, 'UPDATE'))
           OR (r.relname NOT IN (
                   'anlass_anmeldungen', 'kontakte', 'besucher_zaehler', 'besucher_sitzung', 'besucher_seite'
               ) AND has_any_column_privilege('amc_homepage', r.oid, 'INSERT')) THEN
            RAISE EXCEPTION 'Homepage role has unexpected write privileges on %.%', r.nspname, r.relname;
        END IF;
        IF (r.relkind = 'v' OR r.relname IN ('besucher_zaehler', 'besucher_sitzung', 'besucher_seite'))
           AND NOT has_table_privilege('amc_homepage', r.oid, 'SELECT') THEN
            RAISE EXCEPTION 'Homepage role cannot read %.%', r.nspname, r.relname;
        END IF;
        IF r.relname NOT IN (
            'anlass_anmeldungen', 'kontakte', 'besucher_zaehler', 'besucher_sitzung', 'besucher_seite',
            'oeffentliche_parameter', 'oeffentliche_geschaeftsjahre', 'oeffentliche_news', 'oeffentliche_berichte',
            'oeffentliche_jahre', 'oeffentliche_clubmeister', 'oeffentliche_kegelmeister',
            'clubmeister_uebersicht', 'kegelmeister_uebersicht', 'oeffentliche_agenda', 'anlass_fuer_anmeldung'
        ) AND (
            has_any_column_privilege('amc_homepage', r.oid, 'SELECT,INSERT,UPDATE,REFERENCES')
            OR has_table_privilege('amc_homepage', r.oid, 'DELETE,TRUNCATE,TRIGGER')
        ) THEN
            RAISE EXCEPTION 'Homepage role has unexpected access to %.%', r.nspname, r.relname;
        END IF;
    END LOOP;
    IF NOT has_column_privilege('amc_homepage', 'verwaltung.anlass_anmeldungen', 'id', 'SELECT')
       OR NOT has_column_privilege('amc_homepage', 'verwaltung.anlass_anmeldungen', 'anlassid', 'SELECT')
       OR NOT has_column_privilege('amc_homepage', 'verwaltung.anlass_anmeldungen', 'email', 'SELECT')
       OR NOT has_column_privilege('amc_homepage', 'website.kontakte', 'id', 'SELECT') THEN
        RAISE EXCEPTION 'Homepage role is missing required column SELECT privileges';
    END IF;
    FOR r IN
        SELECT table_name FROM (VALUES
            ('verwaltung.anlass_anmeldungen'), ('website.kontakte'), ('website.besucher_zaehler'),
            ('website.besucher_sitzung'), ('website.besucher_seite')
        ) tables(table_name)
    LOOP
        IF NOT has_table_privilege('amc_homepage', r.table_name, 'INSERT') THEN
            RAISE EXCEPTION 'Homepage role cannot insert into %', r.table_name;
        END IF;
    END LOOP;
    IF NOT has_table_privilege('amc_homepage', 'website.besucher_zaehler', 'UPDATE')
       OR NOT has_table_privilege('amc_homepage', 'website.besucher_sitzung', 'UPDATE') THEN
        RAISE EXCEPTION 'Homepage role cannot update visitor statistics';
    END IF;
    FOR r IN
        SELECT pg_get_serial_sequence(table_name, 'id') AS sequence_name
        FROM (VALUES ('verwaltung.anlass_anmeldungen'), ('website.kontakte')) tables(table_name)
    LOOP
        IF r.sequence_name IS NULL
           OR NOT has_sequence_privilege('amc_homepage', r.sequence_name, 'USAGE') THEN
            RAISE EXCEPTION 'Homepage role is missing a required sequence privilege';
        END IF;
    END LOOP;
    FOR r IN
        SELECT c.oid, n.nspname, c.relname
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname IN ('verwaltung', 'meisterschaft', 'buchhaltung', 'system', 'website')
          AND c.relkind = 'S'
    LOOP
        IF NOT has_sequence_privilege('amc_admin', r.oid, 'USAGE') THEN
            RAISE EXCEPTION 'Admin role cannot use sequence %.%', r.nspname, r.relname;
        END IF;
    END LOOP;
    FOR r IN
        SELECT p.oid, p.proname, owner_role.rolname AS owner_name
        FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        JOIN pg_roles owner_role ON owner_role.oid = p.proowner
        WHERE n.nspname = 'website' AND p.prokind = 'f' AND p.prosecdef
    LOOP
        IF r.owner_name IN ('amc_admin', 'amc_homepage')
           OR NOT has_function_privilege('amc_admin', r.oid, 'EXECUTE')
           OR NOT has_function_privilege('amc_homepage', r.oid, 'EXECUTE') THEN
            RAISE EXCEPTION 'Unexpected owner or missing execution grant for website.%', r.proname;
        END IF;
        IF EXISTS (
            SELECT 1 FROM pg_proc p,
                LATERAL aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) acl
            WHERE p.oid = r.oid AND acl.grantee = 0 AND acl.privilege_type = 'EXECUTE'
        ) THEN
            RAISE EXCEPTION 'PUBLIC may execute website.%', r.proname;
        END IF;
    END LOOP;
    FOR r IN
        SELECT signature FROM (VALUES
            ('website.adressen_uebersicht(date)'),
            ('website.anlaesse_uebersicht(date,date,date)'),
            ('website.adresse_fuer_anmeldung(text,text,text)'),
            ('website.adressen_abmelden(text,timestamptz)'),
            ('website.passwort_reset_anfordern(text,text)')
        ) functions(signature)
    LOOP
        IF to_regprocedure(r.signature) IS NULL
           OR NOT has_function_privilege('amc_admin', to_regprocedure(r.signature), 'EXECUTE')
           OR NOT has_function_privilege('amc_homepage', to_regprocedure(r.signature), 'EXECUTE') THEN
            RAISE EXCEPTION 'Missing function or execution grant for %', r.signature;
        END IF;
    END LOOP;
    IF EXISTS (
        SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = 'public' AND p.proname IN ('setJournalNo', 'setYear')
          AND p.prorettype = 'pg_catalog.trigger'::regtype
          AND (p.prosrc ~* 'public[.]"?journal' OR p.prosrc ~* '\myear\s*\(')
    ) THEN
        RAISE EXCEPTION 'Journal trigger functions still use legacy table or year() references';
    END IF;
END $$;

COMMIT;
