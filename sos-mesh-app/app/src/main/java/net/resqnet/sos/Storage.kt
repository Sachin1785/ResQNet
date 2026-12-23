package net.resqnet.sos

import android.content.Context
import androidx.room.Dao
import androidx.room.Database
import androidx.room.Entity
import androidx.room.Insert
import androidx.room.OnConflictStrategy
import androidx.room.PrimaryKey
import androidx.room.Query
import androidx.room.Room
import androidx.room.RoomDatabase
import net.resqnet.mesh.AckTier
import net.resqnet.mesh.Bundle
import net.resqnet.mesh.BundleStore
import net.resqnet.mesh.Priority

/** Room-backed BundleStore (mesh-core interface): bundles survive reboots and app kills. */
@Entity(tableName = "bundles")
data class BundleEntity(
    @PrimaryKey val msgId: String,
    val priority: String,
    val originTs: String,
    val lat: Double,
    val lng: Double,
    val type: String,
    val originDeviceId: String,
    val text: String?,
    val severity: String?,
    val hopCount: Int,
    val ttl: Int,
    val createdAtMs: Long,
    val ackTier: String?,
    val delivered: Boolean = false,
)

@Dao
interface BundleDao {
    @Insert(onConflict = OnConflictStrategy.IGNORE)
    fun insert(e: BundleEntity): Long

    @Query("SELECT * FROM bundles WHERE msgId = :id")
    fun get(id: String): BundleEntity?

    @Query("SELECT * FROM bundles WHERE delivered = 0 ORDER BY priority, createdAtMs")
    fun pending(): List<BundleEntity>

    @Query("UPDATE bundles SET ackTier = :tier, delivered = :delivered WHERE msgId = :id")
    fun setAck(id: String, tier: String, delivered: Boolean)

    @Query("DELETE FROM bundles WHERE msgId = :id")
    fun delete(id: String)
}

@Database(entities = [BundleEntity::class], version = 1, exportSchema = false)
abstract class MeshDatabase : RoomDatabase() {
    abstract fun bundles(): BundleDao

    companion object {
        @Volatile private var instance: MeshDatabase? = null
        fun get(ctx: Context) = instance ?: synchronized(this) {
            instance ?: Room.databaseBuilder(ctx.applicationContext, MeshDatabase::class.java, "mesh.db")
                .allowMainThreadQueries() // small table; calls come from the service's IO scope
                .build().also { instance = it }
        }
    }
}

class RoomBundleStore(private val dao: BundleDao) : BundleStore {
    override fun put(bundle: Bundle): Boolean {
        val existing = dao.get(bundle.msgId)
        if (existing != null) return false
        return dao.insert(bundle.toEntity()) != -1L
    }

    override fun get(msgId: String) = dao.get(msgId)?.takeUnless { it.delivered }?.toBundle()
    override fun all() = dao.pending().map { it.toBundle() }
    override fun remove(msgId: String) = dao.delete(msgId)

    override fun markAcked(msgId: String, tier: AckTier) {
        val current = dao.get(msgId)?.ackTier?.let(AckTier::valueOf)
        if (current == null || tier.ordinal > current.ordinal) dao.setAck(msgId, tier.name, tier == AckTier.GATEWAY)
    }

    override fun ackTier(msgId: String) = dao.get(msgId)?.ackTier?.let(AckTier::valueOf)
}

private fun Bundle.toEntity() = BundleEntity(msgId, priority.name, originTs, lat, lng, type, originDeviceId, text, severity, hopCount, ttl, createdAtMs, null)

private fun BundleEntity.toBundle() = Bundle(msgId, Priority.valueOf(priority), originTs, lat, lng, type, originDeviceId, text, severity, hopCount, ttl, createdAtMs)
