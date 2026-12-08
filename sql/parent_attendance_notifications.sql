-- Parent attendance notifications for the existing SmartAttend schema.
-- Safe to rerun; legacy students may leave usn and parent_email unset until updated.

alter table public.students
  add column if not exists usn text,
  add column if not exists parent_email text;

create unique index if not exists students_usn_unique_idx
  on public.students (lower(btrim(usn)))
  where usn is not null and btrim(usn) <> '';

do $$
begin
  if not exists (
    select 1
    from pg_constraint
    where conname = 'students_parent_email_format_check'
      and conrelid = 'public.students'::regclass
  ) then
    alter table public.students
      add constraint students_parent_email_format_check
      check (
        parent_email is null
        or btrim(parent_email) = ''
        or parent_email ~* '^[^@\s]+@[^@\s]+\.[^@\s]+$'
      ) not valid;
  end if;
end $$;

alter table public.mentors
  add column if not exists parent_attendance_threshold numeric(5,2) not null default 75.00;

update public.mentors
set parent_attendance_threshold = 75.00
where parent_attendance_threshold is null;

alter table public.mentors
  alter column parent_attendance_threshold set default 75.00,
  alter column parent_attendance_threshold set not null;

do $$
begin
  if not exists (
    select 1
    from pg_constraint
    where conname = 'mentors_parent_attendance_threshold_check'
      and conrelid = 'public.mentors'::regclass
  ) then
    alter table public.mentors
      add constraint mentors_parent_attendance_threshold_check
      check (parent_attendance_threshold between 0 and 100) not valid;
  end if;
end $$;

create table if not exists public.parent_attendance_notifications (
  notification_id bigint generated always as identity primary key,
  student_id bigint not null references public.students(student_id) on delete cascade,
  subject_id bigint not null references public.subjects(subject_id) on delete cascade,
  sent_by_mentor bigint not null references public.mentors(id) on delete restrict,
  parent_email text not null,
  attendance_percentage_at_sending numeric(7,3) not null,
  required_percentage numeric(5,2) not null,
  total_classes integer not null,
  attended_classes integer not null,
  missed_classes integer not null,
  notification_status text not null default 'sending'
    check (notification_status in ('sending', 'sent', 'failed')),
  delivery_status text not null default 'unknown'
    check (delivery_status in ('unknown', 'delivered', 'bounced', 'blocked', 'deferred', 'complaint')),
  brevo_message_id text,
  error_message text,
  created_at timestamptz not null default timezone('utc', now()),
  updated_at timestamptz not null default timezone('utc', now()),
  check (attendance_percentage_at_sending between 0 and 100),
  check (required_percentage between 0 and 100),
  check (total_classes > 0),
  check (attended_classes between 0 and total_classes),
  check (missed_classes = total_classes - attended_classes)
);

create index if not exists parent_attendance_notifications_mentor_history_idx
  on public.parent_attendance_notifications (sent_by_mentor, created_at desc);

create index if not exists parent_attendance_notifications_student_subject_history_idx
  on public.parent_attendance_notifications (student_id, subject_id, created_at desc);

create unique index if not exists parent_attendance_notifications_brevo_message_idx
  on public.parent_attendance_notifications (brevo_message_id)
  where brevo_message_id is not null;

alter table public.parent_attendance_notifications enable row level security;

drop policy if exists parent_attendance_notifications_service_role
  on public.parent_attendance_notifications;

create policy parent_attendance_notifications_service_role
  on public.parent_attendance_notifications
  for all
  to service_role
  using (true)
  with check (true);

revoke all on public.parent_attendance_notifications from anon, authenticated;
grant all on public.parent_attendance_notifications to service_role;
revoke all on sequence public.parent_attendance_notifications_notification_id_seq
  from public, anon, authenticated;
grant usage, select
  on sequence public.parent_attendance_notifications_notification_id_seq to service_role;

drop function if exists public.reserve_parent_attendance_notification(
  bigint, bigint, bigint, text, numeric, numeric, integer, integer, integer, integer
);

create or replace function public.reserve_parent_attendance_notification(
  p_mentor_id bigint,
  p_student_id bigint,
  p_subject_id bigint,
  p_parent_email text,
  p_attendance_percentage numeric,
  p_required_percentage numeric,
  p_total_classes integer,
  p_attended_classes integer,
  p_missed_classes integer
)
returns table (notification_id bigint, duplicate boolean)
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
  reserved_id bigint;
begin
  if p_mentor_id is null
     or p_student_id is null
     or p_subject_id is null then
    raise exception using errcode = '22023', message = 'invalid_notification_request';
  end if;

  if p_total_classes is null
     or p_total_classes <= 0
     or p_attended_classes is null
     or p_attended_classes < 0
     or p_attended_classes > p_total_classes
     or p_missed_classes is null
     or p_missed_classes <> p_total_classes - p_attended_classes
     or p_attendance_percentage is null
     or p_attendance_percentage < 0
     or p_attendance_percentage > 100
     or p_required_percentage is null
     or p_required_percentage < 0
     or p_required_percentage > 100
     or p_attendance_percentage >= p_required_percentage then
    raise exception using errcode = '22023', message = 'attendance_no_longer_below_threshold';
  end if;

  perform pg_advisory_xact_lock(
    hashtextextended(p_student_id::text || ':' || p_subject_id::text, 0)
  );

  if not exists (
    select 1
    from public.mentor_mentees mm
    join public.mentors m on m.id = mm.mentor_id
    join public.subject_students ss on ss.student_id = mm.student_id
    join public.students s on s.student_id = mm.student_id
    where mm.mentor_id = p_mentor_id
      and mm.student_id = p_student_id
      and mm.is_active
      and mm.status = 'accepted'
      and m.is_active
      and ss.subject_id = p_subject_id
      and lower(btrim(s.parent_email)) = lower(btrim(p_parent_email))
  ) then
    raise exception using errcode = '42501', message = 'mentor_not_authorized_or_parent_email_changed';
  end if;

  if exists (
    select 1
    from public.parent_attendance_notifications n
    where n.student_id = p_student_id
      and n.subject_id = p_subject_id
      and n.notification_status = 'sending'
      and n.created_at >= now() - interval '30 minutes'
  ) then
    return query select null::bigint, true;
    return;
  end if;

  insert into public.parent_attendance_notifications (
    student_id,
    subject_id,
    sent_by_mentor,
    parent_email,
    attendance_percentage_at_sending,
    required_percentage,
    total_classes,
    attended_classes,
    missed_classes,
    notification_status,
    delivery_status
  ) values (
    p_student_id,
    p_subject_id,
    p_mentor_id,
    lower(btrim(p_parent_email)),
    p_attendance_percentage,
    p_required_percentage,
    p_total_classes,
    p_attended_classes,
    p_missed_classes,
    'sending',
    'unknown'
  )
  returning parent_attendance_notifications.notification_id into reserved_id;

  return query select reserved_id, false;
end;
$$;

revoke all on function public.reserve_parent_attendance_notification(
  bigint, bigint, bigint, text, numeric, numeric, integer, integer, integer
) from public, anon, authenticated;

grant execute on function public.reserve_parent_attendance_notification(
  bigint, bigint, bigint, text, numeric, numeric, integer, integer, integer
) to service_role;

comment on column public.students.parent_email is
  'Sensitive guardian contact; read only by the server-side application for an authorized assigned mentor.';

comment on column public.parent_attendance_notifications.delivery_status is
  'Brevo API acceptance is recorded as unknown delivery; update only from a verified Brevo webhook.';

notify pgrst, 'reload schema';
