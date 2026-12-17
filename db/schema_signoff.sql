-- =====================================================================
--  Sign-off queue, step 1 (docs/SIGNOFF_QUEUE.md §7)
--  How each flight was signed off. Additive and idempotent -- safe to
--  re-run. IRIS applies it at every startup (backend/app/routers/signoff.py);
--  it does nothing until the rule-check tables exist.
-- =====================================================================
do $$
begin
    if to_regclass('flight_evaluations') is not null then
        -- where the sign-off was made: 'queue' (Sign-off page, one flight after another)
        -- or 'review' (the Sign off button on a flight opened from Sessions).
        -- null = signed off before this column existed
        alter table flight_evaluations add column if not exists signed_off_via text;
        if not exists (select 1 from pg_constraint where conname = 'flight_evaluations_signed_off_via_check') then
            alter table flight_evaluations add constraint flight_evaluations_signed_off_via_check
                check (signed_off_via is null or signed_off_via in ('review', 'queue'));
        end if;
        -- queue: seconds from opening the flight to signing it off
        alter table flight_evaluations add column if not exists review_seconds real;
        create index if not exists flight_evaluations_signed_off on flight_evaluations (signed_off_at);
    end if;
end
$$;
