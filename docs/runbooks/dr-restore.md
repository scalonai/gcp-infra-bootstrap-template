# Disaster recovery

What survives the loss of the cluster:

- **Git**: every manifest and toggle.
- **Terraform state**: FAST's versioned GCS bucket.
- **Secret Manager**: Grafana admin, Alertmanager receivers, the edge backend certificate.
- **Backup for GKE**: the stateful namespaces, `monitoring` by default (VictoriaMetrics data). It runs daily
  at 03:00 UTC and keeps `backup_for_gke.retain_days` of backups.

The cluster itself is disposable (design §6.8, decision D15). Recovery means: recreate the cluster, let
Argo CD rebuild the platform, and restore the data.

## Recover a lost cluster

1. **Recreate the cluster.** Run the layer-2 workflow or `make plan-2-cluster apply-2-cluster`. Terraform
   recreates the cluster under the same name.
   - The backup plan, the restore plan and their backups live outside the cluster and are kept.
   - If they were deleted too, Terraform recreates the plans, but there is nothing to restore.
2. **Bootstrap.** `make plan-3-bootstrap apply-3-bootstrap` installs Argo CD and the root ApplicationSet.
   Argo CD then syncs the platform: wait until every Application is `Synced/Healthy`
   (`kubectl get applications -n argocd`).
3. **Restore the data.** Pick the most recent successful backup:

   ```bash
   PROJECT=<project>; LOCATION=<region>; CLUSTER=<cluster_name>
   gcloud container backup-restore backups list --project=$PROJECT --location=$LOCATION \
     --backup-plan=$CLUSTER-stateful --filter="state=SUCCEEDED" --sort-by=~createTime --limit=1
   ```

   Then restore it with the pre-created restore plan (`terraform output backup_restore_plan_id` in layer 2):

   ```bash
   gcloud container backup-restore restores create dr-$(date +%Y%m%d-%H%M) \
     --project=$PROJECT --location=$LOCATION \
     --restore-plan=$CLUSTER-stateful-restore \
     --backup=projects/$PROJECT/locations/$LOCATION/backupPlans/$CLUSTER-stateful/backups/<backup>
   ```

   The restore plan replaces what Argo CD already created in `monitoring` (`DELETE_AND_RESTORE`). This
   lets the restored PVC bind to the restored disk. Cluster-scoped resources are not restored, because
   Argo CD owns them.
4. **Check.** Grafana shows history from before the incident. If Argo CD reports `monitoring` resources
   `OutOfSync` after the restore, sync them.

Record the time from step 1 to step 4. Validation S7 uses it as the RTO baseline.

## Drills

Do not run `terraform destroy` on layer 2 or `teardown.sh` for a drill: both delete the backup plan and its
backups. Delete only the cluster:

```bash
gcloud container clusters delete <cluster_name> --project=<project> --location=<region>
```

Then follow the recovery steps above. Layer 2 should recreate the cluster and leave the backup plan and
restore plan unchanged. They reference the cluster by an id built from its name
(`infra/envs/prod/2-cluster/main.tf`), so a recreated cluster does not force their replacement. If a plan
ever shows the backup plan being replaced, stop: replacing it deletes its backups.

## What is not backed up

- **Kubernetes Secrets**: all come from Secret Manager through External Secrets.
- **Grafana state**: dashboards come from Git, and Grafana persistence is off.
- **Cloud Trace and Cloud Logging data**: managed by Google, with their own retention.
- **Team workloads' data**: add their stateful namespaces to `backup_for_gke.namespaces`.
