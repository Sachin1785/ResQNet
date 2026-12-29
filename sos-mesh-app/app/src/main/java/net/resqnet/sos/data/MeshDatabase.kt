package net.resqnet.sos.data

import android.content.Context
import androidx.room.Database
import androidx.room.Room
import androidx.room.RoomDatabase

/**
 * Clean v1 schema for app v2 (the earlier shell's database was never released, so there is no
 * migration from it; the file name changed so an old install cannot collide).
 * Add Migration objects here for any later schema change; exported schemas live in app/schemas.
 */
@Database(
    entities = [BundleEntity::class, AckEntity::class, PeerEntity::class, NodeStateEntity::class],
    version = 1,
    exportSchema = true,
)
abstract class MeshDatabase : RoomDatabase() {
    abstract fun bundleDao(): BundleDao
    abstract fun ackDao(): AckDao
    abstract fun peerDao(): PeerDao
    abstract fun nodeStateDao(): NodeStateDao

    companion object {
        const val NAME = "resqnet-mesh-v2.db"

        @Volatile private var instance: MeshDatabase? = null

        fun get(ctx: Context): MeshDatabase = instance ?: synchronized(this) {
            instance ?: build(ctx.applicationContext, NAME).also { instance = it }
        }

        /** Small tables and short queries; the mesh calls them from IO threads and BLE binder threads,
         * but a stray main-thread call must not crash an SOS relay in the field. */
        fun build(ctx: Context, name: String?): MeshDatabase {
            val builder = if (name == null) {
                Room.inMemoryDatabaseBuilder(ctx, MeshDatabase::class.java)
            } else {
                Room.databaseBuilder(ctx, MeshDatabase::class.java, name)
            }
            return builder.allowMainThreadQueries().build()
        }
    }
}
