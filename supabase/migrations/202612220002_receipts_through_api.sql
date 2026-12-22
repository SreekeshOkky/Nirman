-- Receipts are uploaded through the API, which checks the file and links it to
-- an entry. Site members could still write to the bucket directly, and builders
-- could replace or delete files with no record. Reading stays as it was.
drop policy if exists "Site members can upload receipts" on storage.objects;
drop policy if exists "Builders can update receipts" on storage.objects;
drop policy if exists "Builders can delete receipts" on storage.objects;
