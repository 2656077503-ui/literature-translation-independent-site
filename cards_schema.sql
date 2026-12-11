-- Dedicated tables for the independent site. No customer plaintext code is stored.
begin;

create table if not exists public.lit_public_translation_cards (
  code_hash char(64) primary key,
  total_uses integer,
  remaining_uses integer,
  enabled boolean not null default true,
  created_at timestamptz not null default now(),
  check (
    (total_uses is null and remaining_uses is null)
    or (total_uses is not null and remaining_uses is not null
        and total_uses >= 1 and remaining_uses >= 0 and remaining_uses <= total_uses)
  )
);

create table if not exists public.lit_public_translation_deliveries (
  id bigint generated always as identity primary key,
  code_hash char(64) not null references public.lit_public_translation_cards(code_hash),
  service text not null check (service in ('zh-en','en-zh-figures')),
  input_sha256 char(64) not null,
  payload_base64 text not null,
  created_at timestamptz not null default now(),
  unique (code_hash, service, input_sha256)
);

create index if not exists lit_public_translation_deliveries_card_idx
  on public.lit_public_translation_deliveries(code_hash, id desc);

alter table public.lit_public_translation_cards enable row level security;
alter table public.lit_public_translation_deliveries enable row level security;
revoke all on public.lit_public_translation_cards, public.lit_public_translation_deliveries
  from public, anon, authenticated;
grant select, insert, update on public.lit_public_translation_cards to service_role;
grant select, insert on public.lit_public_translation_deliveries to service_role;
grant usage, select on sequence public.lit_public_translation_deliveries_id_seq to service_role;

create or replace function public.lit_save_public_translation_delivery(
  p_code_hash char(64), p_service text, p_input_sha256 char(64),
  p_payload_base64 text
) returns jsonb language plpgsql set search_path = pg_catalog, public as $$
declare
  v_card public.lit_public_translation_cards%rowtype;
  v_id bigint;
begin
  if p_service not in ('zh-en','en-zh-figures')
     or p_input_sha256 !~ '^[0-9a-f]{64}$'
     or p_payload_base64 is null or length(p_payload_base64) > 8000000 then
    return jsonb_build_object('ok',false);
  end if;
  select * into v_card from public.lit_public_translation_cards
    where code_hash = p_code_hash for update;
  if not found or not v_card.enabled then
    return jsonb_build_object('ok',false);
  end if;
  select id into v_id from public.lit_public_translation_deliveries
    where code_hash = p_code_hash and service = p_service
      and input_sha256 = p_input_sha256;
  if found then
    return jsonb_build_object('ok',true,'replayed',true,'remaining',v_card.remaining_uses);
  end if;
  if v_card.remaining_uses is not null and v_card.remaining_uses < 1 then
    return jsonb_build_object('ok',false);
  end if;
  insert into public.lit_public_translation_deliveries(
    code_hash,service,input_sha256,payload_base64
  ) values (p_code_hash,p_service,p_input_sha256,p_payload_base64);
  if v_card.remaining_uses is not null then
    update public.lit_public_translation_cards
      set remaining_uses = remaining_uses - 1
      where code_hash = p_code_hash;
  end if;
  return jsonb_build_object(
    'ok',true,'replayed',false,
    'remaining',case when v_card.remaining_uses is null
                     then null else v_card.remaining_uses - 1 end
  );
end;
$$;

create or replace function public.lit_top_up_public_translation_card(
  p_code_hash char(64), p_add_uses integer
) returns jsonb language plpgsql set search_path = pg_catalog, public as $$
declare
  v_card public.lit_public_translation_cards%rowtype;
begin
  if p_add_uses is not null and p_add_uses not in (1,5,10) then
    return jsonb_build_object('ok',false);
  end if;
  select * into v_card from public.lit_public_translation_cards
    where code_hash = p_code_hash for update;
  if not found or not v_card.enabled then
    return jsonb_build_object('ok',false);
  end if;
  if p_add_uses is null then
    update public.lit_public_translation_cards
      set total_uses = null, remaining_uses = null where code_hash = p_code_hash;
    return jsonb_build_object('ok',true,'remaining',null);
  end if;
  if v_card.total_uses is null then
    return jsonb_build_object('ok',true,'remaining',null,'already_unlimited',true);
  end if;
  update public.lit_public_translation_cards
    set total_uses = total_uses + p_add_uses,
        remaining_uses = remaining_uses + p_add_uses
    where code_hash = p_code_hash;
  return jsonb_build_object('ok',true,'remaining',v_card.remaining_uses + p_add_uses);
end;
$$;

revoke all on function public.lit_save_public_translation_delivery(char(64),text,char(64),text)
  from public, anon, authenticated;
grant execute on function public.lit_save_public_translation_delivery(char(64),text,char(64),text)
  to service_role;
revoke all on function public.lit_top_up_public_translation_card(char(64),integer)
  from public, anon, authenticated;
grant execute on function public.lit_top_up_public_translation_card(char(64),integer)
  to service_role;

notify pgrst, 'reload schema';
commit;
