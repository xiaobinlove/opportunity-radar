-- v1.4: 原始信号与运行批次关联 + 误杀捞回标记

alter table if exists public.raw_signals
  add column if not exists run_id uuid references public.pipeline_runs(id) on delete set null;

alter table if exists public.raw_signals
  add column if not exists rescued_at timestamp with time zone;

create index if not exists idx_raw_signals_run_id
  on public.raw_signals (run_id);

create index if not exists idx_raw_signals_rescued_at
  on public.raw_signals (rescued_at desc)
  where rescued_at is not null;
