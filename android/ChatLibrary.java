package org.nexus.mobile;

import android.content.ContentValues;
import android.content.Context;
import android.content.SharedPreferences;
import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;
import android.database.sqlite.SQLiteOpenHelper;
import java.io.ByteArrayOutputStream;
import java.nio.charset.StandardCharsets;
import java.util.Locale;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/** Application-private chat store. The initial index never loads message bodies or images. */
final class ChatLibrary extends SQLiteOpenHelper {
    private final SharedPreferences prefs;
    private boolean ready;
    private static final int PART = 256 * 1024;

    ChatLibrary(Context context, SharedPreferences prefs) {
        super(context, "chat-library.db", null, 2);
        this.prefs = prefs;
    }

    @Override public void onConfigure(SQLiteDatabase db) {
        db.setForeignKeyConstraintsEnabled(true);
    }

    @Override public void onCreate(SQLiteDatabase db) {
        db.execSQL("CREATE TABLE chats (id TEXT PRIMARY KEY, meta TEXT NOT NULL)");
        db.execSQL("CREATE TABLE imports (source TEXT PRIMARY KEY)");
        createContentTables(db);
    }

    private static void createContentTables(SQLiteDatabase db) {
        db.execSQL("CREATE TABLE content (id TEXT REFERENCES chats ON DELETE CASCADE, field TEXT, " +
            "part INTEGER, value BLOB NOT NULL, PRIMARY KEY(id,field,part)) WITHOUT ROWID");
        db.execSQL("CREATE TABLE searchable (id TEXT PRIMARY KEY REFERENCES chats ON DELETE CASCADE, plain TEXT)");
    }

    @Override public void onUpgrade(SQLiteDatabase db, int from, int to) {
        if (from!=1 || to!=2) throw new IllegalStateException("Unsupported chat library version");
        db.execSQL("ALTER TABLE chats RENAME TO prior");
        db.execSQL("CREATE TABLE chats (id TEXT PRIMARY KEY, meta TEXT NOT NULL)");
        createContentTables(db);
        db.execSQL("INSERT INTO chats SELECT id, meta FROM prior ORDER BY rowid");
        db.execSQL("INSERT INTO searchable SELECT id, plain FROM prior");
        for (String field : new String[]{"body","photo"}) {
            db.execSQL("WITH RECURSIVE parts(id,n) AS (SELECT id,0 FROM prior WHERE length("+field+")>0 " +
                "UNION ALL SELECT p.id,n+1 FROM parts p JOIN prior t ON p.id=t.id WHERE length(t."+field+")>(n+1)*"+PART+") " +
                "INSERT INTO content SELECT p.id,'"+field+"',n,substr(t."+field+",n*"+PART+"+1,"+PART+") " +
                "FROM parts p JOIN prior t ON p.id=t.id");
        }
        db.execSQL("DROP TABLE prior");
    }

    private static String textIndex(JSONArray rows) throws JSONException {
        StringBuilder plain = new StringBuilder();
        for (int i=0; i<rows.length(); i++) {
            if (i>0) plain.append('\n');
            plain.append(rows.getJSONObject(i).optString("text"));
        }
        return plain.toString().toLowerCase(Locale.ROOT);
    }

    private synchronized SQLiteDatabase database() throws JSONException {
        SQLiteDatabase db = getWritableDatabase();
        if (ready) return db;
        if (prefs.contains("history")) {
            db.beginTransaction();
            try (Cursor state = db.rawQuery("SELECT 1 FROM imports WHERE source='legacy'", null)) {
                if (!state.moveToFirst()) {
                    importLegacy(db, prefs.getString("history","[]"));
                    db.execSQL("INSERT INTO imports VALUES ('legacy')");
                }
                db.setTransactionSuccessful();
            } finally {
                db.endTransaction();
            }
            // If the process dies here the committed marker prevents duplicate
            // imports. On any parse/space error the original preference remains.
            prefs.edit().remove("history").apply();
        }
        ready = true;
        return db;
    }

    private static void importLegacy(SQLiteDatabase db, String history) throws JSONException {
        // Decode one conversation at a time to limit peak memory with photos.
        org.json.JSONTokener parser=new org.json.JSONTokener(history);
        if (parser.nextClean()!='[') throw new JSONException("Missing history list");
        char marker=parser.nextClean();
        int i=0;
        if(marker!=']'){
            parser.back();
            for(;;){
                JSONArray messages=new JSONArray(parser);
                if(messages.length()>0){
                    String id="legacy-"+i;
                    String title=messages.getJSONObject(0).optString("text");
                    if(title.length()>120)title=title.substring(0,title.offsetByCodePoints(0,Math.min(100,title.codePointCount(0,title.length()))));
                    JSONObject meta=new JSONObject().put("id",id).put("label",title.isEmpty()?"照片":title).put("updated",0);
                    String body=messages.toString();
                    write(db,id,meta.toString(),body,null,textIndex(messages));
                    if(!body.equals(read(db,id,"body")))throw new IllegalStateException("Migration incomplete");
                }
                i++;
                marker=parser.nextClean();
                if(marker==']')break;
                if(marker!=',')throw new JSONException("Bad history separator");
            }
        }
        if(parser.nextClean()!=0)throw new JSONException("Unexpected history data");
    }

    String index() throws JSONException {
        JSONArray list = new JSONArray();
        try (Cursor c = database().rawQuery("SELECT meta FROM chats ORDER BY rowid", null)) {
            while (c.moveToNext()) list.put(new JSONObject(c.getString(0)));
        }
        return list.toString();
    }

    private static String read(SQLiteDatabase db, String id, String field) {
        ByteArrayOutputStream raw = new ByteArrayOutputStream();
        try (Cursor c = db.rawQuery("SELECT part,value FROM content WHERE id=? AND field=? ORDER BY part",
                new String[]{id,field})) {
            int expected=0;
            while (c.moveToNext()) {
                if(c.getInt(0)!=expected++)throw new IllegalStateException("Incomplete chat");
                byte[] part = c.getBlob(1);
                raw.write(part,0,part.length);
            }
        }
        return new String(raw.toByteArray(),StandardCharsets.UTF_8);
    }

    String open(String id, boolean photo) throws JSONException {
        SQLiteDatabase db=database();
        try (Cursor row=db.rawQuery("SELECT 1 FROM chats WHERE id=?",new String[]{id})) {
            if(!row.moveToFirst())throw new IllegalStateException("Missing conversation");
        }
        return read(db, id, photo ? "photo" : "body");
    }

    // Keep an in-progress reply apart from its potentially multi-megabyte
    // conversation. Committing a new turn or its final reply clears this
    // checkpoint atomically with the message body.
    boolean checkpoint(String id, String run, String text) throws JSONException {
        if (run == null || run.isEmpty() || text == null || text.isEmpty()) return false;
        SQLiteDatabase db=database();
        db.beginTransaction();
        try (Cursor row=db.rawQuery("SELECT meta FROM chats WHERE id=?",new String[]{id})) {
            if (!row.moveToFirst()) return false;
            JSONObject meta=new JSONObject(row.getString(0));
            if (!meta.optBoolean("pending") || !run.equals(meta.optString("runId"))) return false;
            put(db,id,"partial",text);
            db.setTransactionSuccessful();
            return true;
        } finally {
            db.endTransaction();
        }
    }

    String partial(String id) throws JSONException {
        return read(database(), id, "partial");
    }

    private static void put(SQLiteDatabase db, String id, String field, String data) {
        db.delete("content", "id=? AND field=?",new String[]{id,field});
        byte[] raw=data.getBytes(StandardCharsets.UTF_8);
        // SQLite BLOBs are stored in independently bounded chunks, so one
        // large attachment can never overflow an Android CursorWindow.
        for(int i=0; i<raw.length; i+=PART){
            byte[] part=java.util.Arrays.copyOfRange(raw,i,Math.min(i+PART,raw.length));
            db.execSQL("INSERT INTO content VALUES (?,?,?,?)",new Object[]{id,field,i/PART,part});
        }
    }

    private static void write(SQLiteDatabase db,String id,String metadata,String messages,String photo,String plain){
        ContentValues values=new ContentValues();
        values.put("meta",metadata);
        if(db.update("chats",values,"id=?",new String[]{id})==0){
            values.put("id",id);
            db.insertOrThrow("chats",null,values);
        }
        if(messages!=null){
            put(db,id,"body",messages);
            db.delete("content","id=? AND field='partial'",new String[]{id});
            db.execSQL("INSERT OR REPLACE INTO searchable VALUES (?,?)",new Object[]{id,plain});
        }
        if(photo!=null)put(db,id,"photo",photo);
    }

    void save(String metadata, String messages, String photo) throws JSONException {
        JSONObject meta = new JSONObject(metadata);
        String id = meta.getString("id");
        if (id.isEmpty() || id.length()>64 || metadata.length()>200000) throw new JSONException("Invalid metadata");
        String plain=messages==null?null:textIndex(new JSONArray(messages));
        SQLiteDatabase db=database();
        db.beginTransaction();
        try{
            write(db,id,metadata,messages,photo,plain);
            db.setTransactionSuccessful();
        }finally{db.endTransaction();}
    }

    String find(String query) throws JSONException {
        JSONArray ids = new JSONArray();
        String needle = query.trim().toLowerCase(Locale.ROOT);
        if (!needle.isEmpty()) {
            try (Cursor c = database().rawQuery("SELECT id FROM searchable WHERE instr(plain,?)>0",new String[]{needle})) {
                while (c.moveToNext()) ids.put(c.getString(0));
            }
        }
        return ids.toString();
    }

    boolean delete(String id) throws JSONException {
        return database().delete("chats","id=?",new String[]{id})==1;
    }
}
