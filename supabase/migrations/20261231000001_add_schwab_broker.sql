-- Add 'schwab' to broker CHECK constraints for SnapTrade read-only overview accounts.
-- Safe to run once against existing Supabase PostgreSQL schema (v1_core_schema).

do $$
declare
    tbl text;
    con_name text;
begin
    foreach tbl in array array['accounts', 'positions', 'tax_lots', 'transactions', 'cash_balances']
    loop
        for con_name in
            select c.conname
            from pg_constraint c
            join pg_class r on r.oid = c.conrelid
            join pg_namespace n on n.oid = r.relnamespace
            where n.nspname = 'public'
              and r.relname = tbl
              and c.contype = 'c'
              and pg_get_constraintdef(c.oid) ilike '%broker%'
              and pg_get_constraintdef(c.oid) ilike '%fidelity%'
        loop
            execute format('alter table public.%I drop constraint %I', tbl, con_name);
        end loop;

        execute format(
            'alter table public.%I add constraint %I check (broker in (''fidelity'', ''robinhood'', ''schwab''))',
            tbl,
            tbl || '_broker_check'
        );
    end loop;
end $$;
