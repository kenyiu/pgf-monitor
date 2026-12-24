"""Live OSO Static Model client. Quarantined: never imported by unit tests.

Used by `fpm land` and `scripts/corrections.py`. Mutation names, input shapes, and response field accessors
are confirmed against the live api.oso.xyz endpoint via scripts/live_land_smoke.py.
"""

from __future__ import annotations

import time

import requests
from pyoso import Client

from fpm.oso.client import RunInfo

_TERMINAL = {"SUCCESS", "FAILED", "CANCELED"}


class GraphqlStaticModelClient:
    """Implements the `StaticModelClient` protocol (fpm.land) against api.oso.xyz/v1/graphql."""

    def __init__(
        self,
        api_key: str,
        org_id: str,
        endpoint: str = "https://api.oso.xyz/v1/graphql",
        poll_attempts: int = 30,
        poll_sleep: float = 10.0,
    ) -> None:
        self._endpoint = endpoint
        self._org_id = org_id
        self._headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        self._sql = Client(api_key=api_key)
        self._poll_attempts = poll_attempts
        self._poll_sleep = poll_sleep

    def _gql(self, query: str, variables: dict) -> dict:
        r = requests.post(
            self._endpoint,
            headers=self._headers,
            json={"query": query, "variables": variables},
            timeout=60,
        )
        if r.status_code == 400:
            # A schema change fails GraphQL validation as a bare 400, and raise_for_status drops
            # the body that names the offending field. Both static-model outages (2026-08-27,
            # 2026-10-16) read as an anonymous HTTPError in the run log; keep the message.
            raise requests.HTTPError(f"400 from {self._endpoint}: {r.text[:1000]}", response=r)
        r.raise_for_status()
        body = r.json()
        if body.get("errors"):
            raise RuntimeError(f"GraphQL errors: {body['errors']}")
        return body["data"]

    def _all_datasets(self, node_fields: str) -> list[dict]:
        """Page through the datasets connection (server caps first at 100)."""
        nodes: list[dict] = []
        after: str | None = None
        query = (
            "query($after:String){ datasets(first:100, after:$after){ "
            "pageInfo{ hasNextPage endCursor } edges{ node{ " + node_fields + " } } } }"
        )
        while True:
            conn = self._gql(query, {"after": after})["datasets"]
            nodes.extend(e["node"] for e in conn["edges"])
            if not conn["pageInfo"]["hasNextPage"]:
                return nodes
            after = conn["pageInfo"]["endCursor"]

    def ensure_static_dataset(self, org_id: str, name: str) -> str:
        for node in self._all_datasets("id name orgId"):
            if node["orgId"] == org_id and node["name"] == name:
                return node["id"]
        d = self._gql(
            "mutation($i:CreateDatasetInput!){ createDataset(input:$i){ dataset{ id } } }",
            {
                "i": {
                    "orgId": org_id,
                    "name": name,
                    "displayName": name,
                    "type": "STATIC_MODEL",
                }
            },
        )
        return d["createDataset"]["dataset"]["id"]

    def ensure_static_model(self, org_id: str, dataset_id: str, name: str) -> str:
        """Reuse the static model if it already exists, else create it.

        Must be idempotent, exactly like ensure_static_dataset: `land` republishes the SAME
        two tables on every review, so an unconditional createStaticModel fails with
        ALREADY_EXISTS on the second land and no verdict can ever be published twice.

        The staticModels connection exposes `dataset { id }`, not a flat datasetId, and the
        `where` filter keys on DATABASE COLUMN names (name, org_id, dataset_id).
        """
        d = self._gql(
            "query($w:JSON){ staticModels(first:50, where:$w){ edges{ node{ "
            "id name orgId dataset{ id } } } } }",
            {"w": {"name": {"eq": name}, "dataset_id": {"eq": dataset_id}}},
        )
        for edge in d["staticModels"]["edges"]:
            node = edge["node"]
            if node["orgId"] == org_id and node["dataset"]["id"] == dataset_id:
                return node["id"]
        d = self._gql(
            "mutation($i:CreateStaticModelInput!){ createStaticModel(input:$i){ "
            "staticModel{ id } } }",
            {"i": {"orgId": org_id, "datasetId": dataset_id, "name": name}},
        )
        # ASSUMPTION: response is createStaticModel.staticModel.id (mirrors the
        # createDataset -> dataset{id} shape). Confirmed live.
        return d["createStaticModel"]["staticModel"]["id"]

    def upload_csv(self, static_model_id: str, csv_text: str) -> str:
        """PUT the CSV to a fresh upload slot and return its `uploadId` for the run request."""
        # createStaticModelUploadUrl takes staticModelId directly (not an Input wrapper). Until
        # 2026-10-15 it returned the pre-signed URL as a scalar String; it now returns a
        # `StaticModelUpload { uploadId url }` object, and the run request must name that
        # uploadId. The old no-subselection query failed validation with a bare 400 and froze
        # the warehouse and public mart at 2026-10-15 (introspected live 2026-10-19).
        d = self._gql(
            "mutation($id:ID!){ createStaticModelUploadUrl(staticModelId:$id){ uploadId url } }",
            {"id": static_model_id},
        )
        slot = d["createStaticModelUploadUrl"]
        # The pre-signed URL is S3-style (Cloudflare R2), accepts PUT, and expires 15 minutes
        # after it is issued. Confirmed live.
        r = requests.put(slot["url"], data=csv_text.encode("utf-8"), timeout=60)
        r.raise_for_status()
        return slot["uploadId"]

    def get_runs(self, dataset_id: str) -> list[RunInfo]:
        d = self._gql(
            "query($n:Int!){ runs(first:$n){ edges{ node{ "
            "id status datasetId startedAt finishedAt logsUrl } } } }",
            {"n": 50},
        )
        out = []
        for e in d["runs"]["edges"]:
            n = e["node"]
            if n["datasetId"] == dataset_id:
                out.append(RunInfo(run_id=n["id"], status=n["status"], logs_url=n.get("logsUrl")))
        return out

    def run_static_model(
        self,
        dataset_id: str,
        static_model_id: str,
        upload_id: str,
        write_disposition: str = "REPLACE",
    ) -> None:
        # The payload is `CreateRunGroupPayload`: it has no `run` field, and selecting one fails with
        # a bare 400. The input needs `datasetId` and `staticModelId`. A write that quietly no-ops
        # froze the public tables twice in 2026, so every failure below raises.
        #
        # A third required field arrived 2026-10-16: `uploadId`, naming which upload to load.
        # REPLACE suits a caller republishing its whole table; corrections APPEND one row.
        d = self._gql(
            "mutation($i:CreateStaticModelRunRequestInput!){ "
            "createStaticModelRunRequest(input:$i){ success message "
            "runGroup{ id runs{ edges{ node{ id } } } } } }",
            {
                "i": {
                    "datasetId": dataset_id,
                    "staticModelId": static_model_id,
                    "uploadId": upload_id,
                    "writeDisposition": write_disposition,
                }
            },
        )
        payload = d["createStaticModelRunRequest"]
        group = payload.get("runGroup") or {}
        edges = ((group.get("runs") or {}).get("edges")) or []
        if not edges:
            raise RuntimeError(
                f"createStaticModelRunRequest returned no run for dataset {dataset_id} "
                f"(runGroup={group.get('id')!r}, success={payload.get('success')!r}, "
                f"message={payload.get('message')!r})"
            )
        run_id = edges[0]["node"]["id"]
        last = "unknown"
        for attempt in range(self._poll_attempts):
            try:
                run = {r.run_id: r for r in self.get_runs(dataset_id)}.get(run_id)
            except Exception:
                run = None  # transient; retry on the next attempt
            if run:
                last = run.status
                if last == "SUCCESS":
                    return
                if last in _TERMINAL:
                    raise RuntimeError(f"run {run_id} {last}; logs {run.logs_url}")
            if self._poll_sleep and attempt < self._poll_attempts - 1:
                time.sleep(self._poll_sleep)
        # Falling out of the loop is NOT success, and used to be indistinguishable from it: the
        # caller printed "uploaded ..." either way. A queued run that never got scheduled looked
        # exactly like a republished table. Say so; don't raise, because queue latency is normal
        # and the upload itself has already landed -- the next night republishes the same CSV.
        print(
            f"WARNING: run {run_id} for dataset {dataset_id} still {last} after "
            f"{self._poll_attempts * self._poll_sleep:.0f}s; the table may not be refreshed yet"
        )

    def grant_public(self, static_model_id: str) -> None:
        # Public = READ with no target user/org. GrantResourcePermissionInput has no "targets"
        # field; omitting targetUserId/targetOrgId is what makes the grant public. Confirmed
        # live (returns {success: true}).
        self._gql(
            "mutation($i:GrantResourcePermissionInput!){ "
            "grantResourcePermission(input:$i){ success } }",
            {
                "i": {
                    "id": static_model_id,
                    "resourceType": "STATIC_MODEL",
                    "permissionLevel": "READ",
                }
            },
        )

    def table_full_name(self, dataset_id: str) -> str | None:
        for node in self._all_datasets("id tables{ edges{ node{ fullName } } }"):
            if node["id"] == dataset_id:
                tables = node["tables"]["edges"]
                return tables[0]["node"]["fullName"] if tables else None
        return None

    def query(self, sql: str) -> list[dict]:
        return self._sql.to_pandas(sql).to_dict("records")

    def delete_dataset(self, dataset_id: str) -> None:
        self._gql("mutation($id:ID!){ deleteDataset(id:$id){ success } }", {"id": dataset_id})
