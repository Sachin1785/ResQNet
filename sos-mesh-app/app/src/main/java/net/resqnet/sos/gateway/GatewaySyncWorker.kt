package net.resqnet.sos.gateway

import android.content.Context
import androidx.work.BackoffPolicy as WorkBackoff
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import net.resqnet.sos.App
import java.util.concurrent.TimeUnit

/**
 * Upload with WorkManager retries: a one-shot job on every offline -> online transition (exponential
 * backoff from 30 s while the server is unreachable) and a 15-minute periodic safety net that also
 * runs when the relay service is stopped.
 */
class GatewaySyncWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {
    override suspend fun doWork(): Result {
        val graph = (applicationContext as App).graph
        if (!graph.connectivity.checkNow()) return Result.retry()
        val r = graph.uploader.uploadOnce()
        graph.onUploadResult(r)
        return if (r.retryable) Result.retry() else Result.success()
    }

    companion object {
        private const val NOW = "gateway-sync-now"
        private const val PERIODIC = "gateway-sync-periodic"

        private val online = Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()

        fun kickNow(ctx: Context) {
            val req = OneTimeWorkRequestBuilder<GatewaySyncWorker>()
                .setConstraints(online)
                .setBackoffCriteria(WorkBackoff.EXPONENTIAL, 30, TimeUnit.SECONDS)
                .build()
            WorkManager.getInstance(ctx).enqueueUniqueWork(NOW, ExistingWorkPolicy.REPLACE, req)
        }

        fun schedulePeriodic(ctx: Context) {
            val req = PeriodicWorkRequestBuilder<GatewaySyncWorker>(15, TimeUnit.MINUTES)
                .setConstraints(online)
                .setBackoffCriteria(WorkBackoff.EXPONENTIAL, 30, TimeUnit.SECONDS)
                .build()
            WorkManager.getInstance(ctx).enqueueUniquePeriodicWork(PERIODIC, ExistingPeriodicWorkPolicy.KEEP, req)
        }
    }
}
