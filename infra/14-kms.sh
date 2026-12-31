#!/usr/bin/env bash
# The Cloud KMS key that seals readers' own API keys (GH #192, ADR-149). Run once, by the owner, on his word,
# from WSL; never by an assistant. Runbook: docs/runbooks/own-claude-key-switch-on.md (slice S6).
#
# Creates:
#   - key ring `librarian` in ${REGION} (KMS key rings and keys can never be deleted, only their versions destroyed);
#   - symmetric key `reader-keys` (purpose encryption, software protection, Google's default algorithm);
#   - ONE grant: roles/cloudkms.cryptoKeyEncrypterDecrypter on that key alone (not the ring, not the project) to the
#     API service's runtime account. Nothing else gets it: the jobs run as accounts of their own (infra/12), and the
#     deployer needs none.
#
# What IAM cannot do here: the enrichment handlers run in the same Cloud Run service as the chat, as the same account,
# so IAM limits decrypting to the API service, not to the chat inside it. That line is drawn in code
# (test/unit/test_claude_keys.py pins which modules may name the key store).
#
# The deploy then sets KMS_KEY_NAME=projects/${PROJECT_ID}/locations/${REGION}/keyRings/librarian/cryptoKeys/reader-keys
# (slice S6). Once a reader's key is sealed with this key, the service must never be pointed at another key name: rows
# sealed with any other are refused.
#
# No rotation period is set, so KMS never rotates this key on its own (a decision, ADR-149): what it seals are readers'
# own API keys, which each reader rotates at Anthropic and replaces in Settings, and a rotation here would not re-seal
# the rows already stored. A manual new version, or a rotation period added later, stays readable (decrypt names the
# key, not a version); never destroy a version that still seals rows.
#
# One-shot like the other scripts: a re-run fails on ALREADY_EXISTS. It refuses before creating anything when the key
# ring or key already exists, or the runtime account is missing.
set -euo pipefail
source "$(dirname "$0")/00-config.sh"

KEY_RING="librarian"
KEY="reader-keys"

if ! gcloud iam service-accounts describe "${RUNTIME_SA}" --project="${PROJECT_ID}" >/dev/null 2>&1; then
  echo "Refusing: ${RUNTIME_SA} does not exist." >&2; exit 1
fi
if gcloud kms keyrings describe "${KEY_RING}" --location="${REGION}" --project="${PROJECT_ID}" >/dev/null 2>&1; then
  echo "Refusing: key ring ${KEY_RING} already exists in ${REGION}; read it before creating anything." >&2; exit 1
fi

gcloud services enable cloudkms.googleapis.com --project="${PROJECT_ID}"
gcloud kms keyrings create "${KEY_RING}" --location="${REGION}" --project="${PROJECT_ID}"
gcloud kms keys create "${KEY}" --keyring="${KEY_RING}" --location="${REGION}" --project="${PROJECT_ID}" \
  --purpose=encryption
gcloud kms keys add-iam-policy-binding "${KEY}" --keyring="${KEY_RING}" --location="${REGION}" \
  --project="${PROJECT_ID}" \
  --member="serviceAccount:${RUNTIME_SA}" \
  --role="roles/cloudkms.cryptoKeyEncrypterDecrypter"

echo "Created ${KEY_RING}/${KEY} in ${REGION}; ${RUNTIME_SA} may encrypt and decrypt with that key alone."
echo "KMS_KEY_NAME=projects/${PROJECT_ID}/locations/${REGION}/keyRings/${KEY_RING}/cryptoKeys/${KEY}"
