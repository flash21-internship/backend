-- M1 rows are all roots. Keep their UUIDs, version numbers and R labels.
ALTER TABLE app.criteria_versions ADD COLUMN IF NOT EXISTS scope jsonb
    NOT NULL DEFAULT '{"type":"initial"}';
ALTER TABLE app.conversations ADD COLUMN IF NOT EXISTS selection_revision bigint
    NOT NULL DEFAULT 0 CHECK (selection_revision >= 0);
UPDATE app.conversations SET selection_revision = 1
WHERE active_result_id IS NOT NULL AND selection_revision = 0;

ALTER TABLE app.initial_results
    ADD COLUMN IF NOT EXISTS result_no integer CHECK (result_no > 0),
    ADD COLUMN IF NOT EXISTS base_result_id uuid;
UPDATE app.initial_results SET result_no = candidate_version WHERE result_no IS NULL;
ALTER TABLE app.initial_results ALTER COLUMN result_no SET NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS result_number
    ON app.initial_results(conversation_id, result_no);
CREATE UNIQUE INDEX IF NOT EXISTS result_root
    ON app.initial_results(conversation_id, candidate_version) WHERE base_result_id IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS result_identity
    ON app.initial_results(conversation_id, candidate_version, id);
ALTER TABLE app.initial_results
    DROP CONSTRAINT IF EXISTS initial_results_conversation_id_candidate_version_key;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conrelid = 'app.initial_results'::regclass
                     AND conname = 'result_parent') THEN
        ALTER TABLE app.initial_results ADD CONSTRAINT result_parent
            FOREIGN KEY (conversation_id, candidate_version, base_result_id)
            REFERENCES app.initial_results(conversation_id, candidate_version, id);
    END IF;
END $$;
