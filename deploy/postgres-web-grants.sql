-- Run as the migration owner after migrate. Pass the unprivileged role with psql -v web_role=...
\set ON_ERROR_STOP on
GRANT USAGE ON SCHEMA public TO :"web_role";
GRANT EXECUTE ON FUNCTION public.household_for_member(bigint), public.household_for_email(text),
    public.household_for_invite(uuid) TO :"web_role";
GRANT SELECT, UPDATE (code) ON chores_household TO :"web_role";
GRANT SELECT, INSERT, UPDATE (password, verified_email, verification_sent_at, last_login) ON chores_member TO :"web_role";
GRANT SELECT, INSERT, DELETE, UPDATE (nonce, issued_at, verification_sent_at) ON chores_invitation TO :"web_role";
GRANT SELECT, INSERT, UPDATE (name, points, active) ON chores_chore TO :"web_role";
GRANT SELECT, INSERT, UPDATE (ending, ended_by_id, ended_at, reason) ON chores_report TO :"web_role";
GRANT SELECT, INSERT ON chores_award TO :"web_role";
GRANT SELECT, INSERT, UPDATE (paid_at, paid_by_id) ON chores_settlement TO :"web_role";
GRANT SELECT, INSERT, UPDATE, DELETE ON django_session TO :"web_role";
GRANT USAGE ON SEQUENCE chores_member_id_seq, chores_invitation_id_seq, chores_chore_id_seq,
    chores_report_id_seq, chores_award_id_seq, chores_settlement_id_seq TO :"web_role";
GRANT SELECT, INSERT, UPDATE (secret, last_step, failures, blocked_until, require_both, offered, version) ON chores_accountauthenticator TO :"web_role";
GRANT SELECT, INSERT, DELETE, UPDATE (verification_sent_at, nonce, code_digest, failures, blocked_until) ON chores_parentsignup TO :"web_role";
GRANT EXECUTE ON FUNCTION public.start_signup_household(uuid), public.eligible_invited_parent(text,bigint),
    public.child_modes_for_actor(), public.may_link_invite(bigint,text,bigint), public.child_departure(bigint,boolean) TO :"web_role";
GRANT SELECT, INSERT, UPDATE (digest, sent_at, failures, blocked_until) ON chores_mailchallenge TO :"web_role";
GRANT SELECT, INSERT, UPDATE (sign_count) ON chores_passkey TO :"web_role";
GRANT SELECT, INSERT, DELETE ON chores_passkeychallenge TO :"web_role";
GRANT EXECUTE ON FUNCTION public.save_family_profile(text,text) TO :"web_role";
GRANT EXECUTE ON FUNCTION public.link_child_signup(uuid,text,text,text) TO :"web_role";
