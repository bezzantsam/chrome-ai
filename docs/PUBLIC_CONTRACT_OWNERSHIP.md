# Ownership of the public Chrome-AI data contract

**Principle:** Chrome-AI owns its public data contract. RateMyGuidePNW is a consumer of it.

## Today (transitional)
* The first proposal, `chrome-public-observations-v1`, was drafted in the RateMyGuidePNW repository
  and its `$id` still points there. That is **legacy**. It is vendored here byte for byte,
  pinned (`LEGACY_V1_SCHEMA_SHA256`) and must not be edited.
* The v2 schemas (`docs/contracts/chrome-public-observations-v2.candidate.schema.json` and
  `...promoted.schema.json`) are authored and pinned in this private repository. Their `$id`
  values are non-resolving URNs (`urn:chrome-ai:contract:...`) because the independent public
  site does not exist yet, and no public URL has been invented.
* The standalone frontend prototype keeps a pinned copy for validation.

## Target
* The canonical, publicly readable contract lives in the independent Chrome-AI public site
  repository, versioned by file name and `schema_version`, hash-pinned by consumers.
* This private repository keeps a mirror used by the builder, with a test that the mirror hash
  equals the pin.
* RateMyGuidePNW keeps **only** a pinned, read-only consumer agreement: the schema hash it
  accepts, which fields it displays, and the rule that it links to Chrome-AI rather than reading
  its data stores. It never edits the contract.

## Safe, versioned migration (proposal; none of it is done)
1. The principal approves the public site repository (not created yet).
2. Copy the two v2 schemas into it unchanged and change only the `$id` to the final public URL.
   Because that changes the bytes, it is a **new file version** (for example `v2.1`), with its own
   pin, never an edit under the v2 pin.
3. Point the builder's pins at the new version in a reviewed change here; keep v2 files so older
   payloads still validate.
4. Update the RateMyGuidePNW consumer agreement to the new pin in its own reviewed PR. Do not
   touch v1 or the shipped consumer meanwhile; v1 consumers keep working because v1 is unchanged.
5. Mark v1 deprecated in documentation only after no consumer depends on it.

No shipped or consumed contract is modified by this repository.
