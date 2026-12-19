package com.agypulse.companion.data.db

import android.content.Context
import androidx.room.Database
import androidx.room.Room
import androidx.room.RoomDatabase

@Database(
    entities = [QueuedEventEntity::class, ActivityLogEntity::class],
    version = 1,
    exportSchema = false,
)
abstract class PulseDatabase : RoomDatabase() {
    abstract fun queuedEventDao(): QueuedEventDao
    abstract fun activityLogDao(): ActivityLogDao

    companion object {
        fun build(context: Context): PulseDatabase =
            Room.databaseBuilder(
                context.applicationContext,
                PulseDatabase::class.java,
                "agy_pulse_companion.db",
            )
                .fallbackToDestructiveMigration(dropAllTables = true)
                .build()
    }
}
