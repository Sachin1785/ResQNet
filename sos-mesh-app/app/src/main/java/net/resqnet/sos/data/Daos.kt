package net.resqnet.sos.data

import androidx.room.Dao
import androidx.room.Insert
import androidx.room.OnConflictStrategy
import androidx.room.Query
import androidx.room.Upsert
import kotlinx.coroutines.flow.Flow

@Dao
interface BundleDao {
    @Insert(onConflict = OnConflictStrategy.REPLACE)
    fun upsert(e: BundleEntity)

    @Query("SELECT * FROM bundles WHERE msgId = :id")
    fun find(id: String): BundleEntity?

    @Query("SELECT * FROM bundles WHERE state = 0 ORDER BY priority, createdAtMs")
    fun carried(): List<BundleEntity>

    @Query("SELECT msgId FROM bundles WHERE state = 0")
    fun carriedIds(): List<String>

    @Query("SELECT COUNT(*) FROM bundles WHERE state = 0")
    fun carriedCount(): Int

    @Query("SELECT COUNT(*) FROM bundles WHERE state = 0 AND priority = :priority")
    fun carriedCountFor(priority: String): Int

    @Query("SELECT COUNT(*) FROM bundles WHERE state = 0 AND own = 1")
    fun carriedOwnCount(): Int

    @Query("UPDATE bundles SET state = :state WHERE msgId = :id")
    fun setState(id: String, state: Int)

    @Query("DELETE FROM bundles WHERE msgId = :id")
    fun delete(id: String)

    @Query(
        """SELECT b.msgId, b.priority, b.type, b.severity, b.text, b.lat, b.lng, b.hopCount, b.ttl, b.copies,
                  b.createdAtMs, b.own, b.state, a.tier
           FROM bundles b LEFT JOIN acks a ON a.msgId = b.msgId
           ORDER BY b.own DESC, b.createdAtMs DESC LIMIT 500"""
    )
    fun observeMessages(): Flow<List<MessageRow>>

    @Query("DELETE FROM bundles")
    fun clear()
}

@Dao
interface AckDao {
    @Upsert
    fun upsert(e: AckEntity)

    @Query("SELECT tier FROM acks WHERE msgId = :id")
    fun tier(id: String): String?

    @Query("SELECT msgId FROM acks WHERE tier = 'GATEWAY' ORDER BY updatedAtMs DESC LIMIT :limit")
    fun recentDelivered(limit: Int): List<String>

    @Query("SELECT COUNT(*) FROM acks WHERE tier = 'GATEWAY'")
    fun deliveredCount(): Int

    /** Keeps only the newest [keep] delivered ids (ACK_CACHE, oldest evicted first). */
    @Query(
        """DELETE FROM acks WHERE tier = 'GATEWAY' AND msgId NOT IN
           (SELECT msgId FROM acks WHERE tier = 'GATEWAY' ORDER BY updatedAtMs DESC LIMIT :keep)"""
    )
    fun trimDelivered(keep: Int)

    @Query("DELETE FROM acks")
    fun clear()
}

@Dao
interface PeerDao {
    @Upsert
    fun upsert(e: PeerEntity)

    @Query("SELECT * FROM peers WHERE tag = :tag")
    fun find(tag: String): PeerEntity?

    @Query("SELECT * FROM peers ORDER BY lastSeenMs DESC LIMIT 200")
    fun observeAll(): Flow<List<PeerEntity>>

    @Query("DELETE FROM peers")
    fun clear()
}

@Dao
interface NodeStateDao {
    @Query("SELECT * FROM node_state WHERE id = 0")
    fun get(): NodeStateEntity?

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    fun put(e: NodeStateEntity)
}
