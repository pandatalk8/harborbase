create schema parity_extra;
grant usage on schema parity_extra to authenticated;
create table parity_extra.labels (name text primary key);
insert into parity_extra.labels values ('fixture');
grant select on parity_extra.labels to authenticated;

create table public.parity_notes (
    id uuid primary key default gen_random_uuid(),
    user_id uuid not null default auth.uid(),
    title text not null,
    unique (user_id, title)
);
alter table public.parity_notes enable row level security;
create policy parity_own_notes on public.parity_notes to authenticated
    using (auth.uid() = user_id) with check (auth.uid() = user_id);
revoke all on public.parity_notes from anon;
grant select, insert, update, delete on public.parity_notes to authenticated;
grant all on public.parity_notes to service_role;

create table public.parity_comments (
    id uuid primary key default gen_random_uuid(),
    note_id uuid not null references public.parity_notes(id) on delete cascade,
    body text not null
);
alter table public.parity_comments enable row level security;
create policy parity_own_comments on public.parity_comments to authenticated
    using (exists (select 1 from public.parity_notes where id = note_id));
grant select, insert on public.parity_comments to authenticated;

create function public.parity_upper(input text) returns text
language sql stable security invoker set search_path = '' as $$ select upper(input) $$;
-- Resolve the helper calls when invoked so a missing helper becomes its own test result.
set check_function_bodies = off;
create function public.parity_identity() returns jsonb
language sql stable security invoker set search_path = '' as $$
    select jsonb_build_object('uid', auth.uid(), 'role', auth.role(), 'sub', auth.jwt()->>'sub')
$$;
reset check_function_bodies;
revoke execute on function public.parity_upper(text), public.parity_identity() from public;
grant execute on function public.parity_upper(text), public.parity_identity() to authenticated;

do $$ begin
    if exists (select 1 from pg_publication where pubname = 'supabase_realtime') then
        alter publication supabase_realtime add table public.parity_notes;
    end if;
    if to_regclass('storage.objects') is not null then
        create policy parity_private_owner on storage.objects to authenticated
            using (bucket_id = 'parity-private' and (storage.foldername(name))[1] = auth.uid()::text)
            with check (bucket_id = 'parity-private' and (storage.foldername(name))[1] = auth.uid()::text);
    end if;
end $$;
notify pgrst, 'reload schema';
