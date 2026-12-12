-- Install only in disposable databases using the local database operator.
BEGIN;
CREATE TABLE IF NOT EXISTS public.parity_private_members (
    topic text NOT NULL,
    user_id uuid NOT NULL,
    may_broadcast boolean NOT NULL,
    may_track_presence boolean NOT NULL,
    PRIMARY KEY (topic, user_id)
);
ALTER TABLE public.parity_private_members ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.parity_private_members FROM PUBLIC, anon, authenticated;
GRANT SELECT ON public.parity_private_members TO authenticated;
GRANT SELECT, INSERT, DELETE ON public.parity_private_members TO service_role;
DROP POLICY IF EXISTS parity_own_membership ON public.parity_private_members;
CREATE POLICY parity_own_membership ON public.parity_private_members
    FOR SELECT TO authenticated USING (user_id = (SELECT auth.uid()));

DROP POLICY IF EXISTS parity_realtime_read ON realtime.messages;
CREATE POLICY parity_realtime_read ON realtime.messages FOR SELECT TO authenticated
    USING (extension IN ('broadcast', 'presence') AND EXISTS (
        SELECT 1 FROM public.parity_private_members AS membership
        WHERE membership.topic = (SELECT realtime.topic())
          AND membership.user_id = (SELECT auth.uid())
    ));

DROP POLICY IF EXISTS parity_realtime_write ON realtime.messages;
CREATE POLICY parity_realtime_write ON realtime.messages FOR INSERT TO authenticated
    WITH CHECK (EXISTS (
        SELECT 1 FROM public.parity_private_members AS membership
        WHERE membership.topic = (SELECT realtime.topic())
          AND membership.user_id = (SELECT auth.uid())
          AND ((extension = 'broadcast' AND membership.may_broadcast)
              OR (extension = 'presence' AND membership.may_track_presence))
    ));
NOTIFY pgrst, 'reload schema';
COMMIT;
