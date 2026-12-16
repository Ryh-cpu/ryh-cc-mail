-- 206: KI-Anbieter OpenAI (Betreiberentscheidung 16.12.2026). Standard für neue Organisationen; KI bleibt aus, bis
-- Betreiber (CCM_AI_ENABLED, Schlüssel) und Organisation (Freigabe je Funktion, Bestätigung der Auftragsverarbeitung) zustimmen.
-- Modellnamen pflegt der Betreiber (CCM_AI_OPENAI_MODELS); die Datenbank prüft nur das Format.
ALTER TABLE ccm.ai_settings DROP CONSTRAINT IF EXISTS ai_settings_provider_check;
ALTER TABLE ccm.ai_settings ADD CONSTRAINT ai_settings_provider_check CHECK (provider IN ('anthropic','openai'));
ALTER TABLE ccm.ai_settings ALTER COLUMN provider SET DEFAULT 'openai';
ALTER TABLE ccm.ai_settings DROP CONSTRAINT IF EXISTS ai_settings_model_check;
ALTER TABLE ccm.ai_settings ADD CONSTRAINT ai_settings_model_check CHECK (model ~ '^[a-z0-9][a-z0-9._:-]{1,63}$');
