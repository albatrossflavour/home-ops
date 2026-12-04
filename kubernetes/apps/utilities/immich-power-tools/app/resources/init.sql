-- Read-only login, limited to the tables Power Tools queries. Rerun on every start.
SELECT 'CREATE ROLE immich_reader' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'immich_reader') \gexec
ALTER ROLE immich_reader LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE CONNECTION LIMIT 20 PASSWORD :'reader_pass';
ALTER ROLE immich_reader SET default_transaction_read_only = on;
GRANT CONNECT ON DATABASE immich TO immich_reader;
GRANT USAGE ON SCHEMA public TO immich_reader;
SELECT format('GRANT SELECT ON public.%I TO immich_reader', t)
  FROM unnest(ARRAY['album', 'album_asset', 'album_user', 'asset', 'asset_exif', 'asset_face', 'face_search',
                    'library', 'person', 'person_group', 'person_user', 'stack', 'tag', 'tag_asset', 'tag_closure']) AS t
 WHERE to_regclass(format('public.%I', t)) IS NOT NULL \gexec
-- Leaves out password, pinCode, and oauthId.
GRANT SELECT (id, email, name, "isAdmin", status, "storageLabel", "profileImagePath", "createdAt", "updatedAt", "deletedAt",
              "quotaSizeInBytes", "quotaUsageInBytes") ON public."user" TO immich_reader;
