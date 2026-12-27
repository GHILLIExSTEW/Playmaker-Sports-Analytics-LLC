begin;

alter table public.capper_share_entries
  add column source_kind text not null default 'share'
  check (source_kind in ('share', 'ballot'));

commit;
