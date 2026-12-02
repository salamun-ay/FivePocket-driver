#!/usr/bin/env python3
"""Adds a custom GPU driver picker (Settings > Import GPU driver / Reset GPU driver) to the single-screen app.
Run from the repository root. Safe to run twice. Stops with a clear message if any anchor text is not found."""
import pathlib
import re
import sys

SRC = pathlib.Path("editions/single-screen/android/app/src")
JAVA = SRC / "main/java/dev/recompbootstrap/smoke"
PROBE = SRC / "debug/cpp/turnip_probe.h"
JNI = SRC / "debug/cpp/private_trace_jni.cpp"


def fail(message):
    sys.exit("PATCH FAILED: " + message)


def edit(path, old, new):
    text = path.read_text(encoding="utf-8")
    if text.count(old) != 1:
        fail("%s: expected exactly one match, found %d, for:\n%s" % (path, text.count(old), old))
    path.write_text(text.replace(old, new), encoding="utf-8")


def edit_re(path, pattern, new):
    text = path.read_text(encoding="utf-8")
    found = re.findall(pattern, text)
    if len(found) != 1:
        fail("%s: expected exactly one match, found %d, for pattern:\n%s" % (path, len(found), pattern))
    path.write_text(re.sub(pattern, lambda m: new, text), encoding="utf-8")


if (JAVA / "CustomDriver.java").exists():
    print("Already applied: nothing to do.")
    sys.exit(0)
for needed in (JAVA / "MenuModel.java", JAVA / "SettingsPages.java", JAVA / "SettingsScreen.java", PROBE, JNI):
    if not needed.exists():
        fail("missing file " + str(needed) + " (run this from the repository root)")

# ---------------------------------------------------------------------------------------------------------- the new Java class
(JAVA / "CustomDriver.java").write_text(r'''package dev.recompbootstrap.smoke;

import android.content.ContentResolver;
import android.database.Cursor;
import android.net.Uri;
import android.os.Build;
import android.provider.OpenableColumns;
import java.io.BufferedInputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;
import org.json.JSONException;
import org.json.JSONObject;

/**
 * Custom GPU driver (Settings > Import GPU driver). Takes an AdrenoTools driver zip (meta.json plus the driver's libraries) or a
 * single .so file, and puts it in files/custom_driver/. The file "active" there names the main library; the native loader
 * (turnip_probe.h) reads it at the game's start. A start that does not live 30 s turns the driver off by itself.
 */
final class CustomDriver {
    static final String DIR = "custom_driver";
    private static final long MAX_BYTES = 300L << 20;
    private static final int MAX_FILES = 64;

    private CustomDriver() {}

    static boolean qualcomm() {
        return "qcom".equalsIgnoreCase(Build.HARDWARE)
                || (Build.VERSION.SDK_INT >= 31 && "Qualcomm".equalsIgnoreCase(Build.SOC_MANUFACTURER));
    }

    /** Removes the imported driver: the game uses the driver that came with the app again. */
    static void reset(File filesDir) {
        deleteTree(new File(filesDir, DIR));
        deleteTree(new File(filesDir, DIR + ".part"));
    }

    /** Imports the chosen file. Returns one plain sentence for the screen (success or the reason it failed). */
    static String importFrom(ContentResolver resolver, Uri uri, File filesDir) {
        if (!qualcomm()) return "A custom GPU driver works only on a Qualcomm Adreno phone.";
        File part = new File(filesDir, DIR + ".part");
        deleteTree(part);
        if (!part.mkdirs()) return "The app could not make a folder for the driver.";
        try {
            String library = stage(resolver, uri, part);
            File live = new File(filesDir, DIR);
            deleteTree(live);
            if (!part.renameTo(live)) throw new IOException("the folder could not be put in place");
            try (OutputStream out = new FileOutputStream(new File(live, "active"))) {
                out.write((library + "\n").getBytes("UTF-8"));
            }
            return "Imported " + library + ". Start the game to use it. If the game does not start within 30 seconds, the app turns the driver off by itself.";
        } catch (IOException | RuntimeException e) {
            deleteTree(part);
            return "The driver could not be imported (" + (e.getMessage() == null ? e.getClass().getSimpleName() : e.getMessage()) + ").";
        }
    }

    /** Copies the chosen file's driver files into dir and returns the main library's name. */
    private static String stage(ContentResolver resolver, Uri uri, File dir) throws IOException {
        String display = displayName(resolver, uri);
        try (InputStream raw = resolver.openInputStream(uri)) {
            if (raw == null) throw new IOException("the file cannot be opened");
            BufferedInputStream in = new BufferedInputStream(raw, 8192);
            in.mark(16);
            byte[] head = new byte[4];
            int n = 0;
            while (n < head.length) {
                int r = in.read(head, n, head.length - n);
                if (r < 0) break;
                n += r;
            }
            in.reset();
            boolean zip = n == 4 && head[0] == 'P' && head[1] == 'K';
            boolean elf = n == 4 && head[0] == 0x7f && head[1] == 'E' && head[2] == 'L' && head[3] == 'F';
            if (zip) return stageZip(in, dir);
            if (elf) {
                String name = display == null ? "" : new File(display).getName();
                if (!name.endsWith(".so") || name.startsWith(".")) throw new IOException("a single driver file must end in .so");
                copy(in, new File(dir, name), MAX_BYTES);
                return name;
            }
            throw new IOException("the file is neither a zip nor a .so file");
        }
    }

    private static String stageZip(InputStream in, File dir) throws IOException {
        ZipInputStream zin = new ZipInputStream(in);
        long total = 0;
        int files = 0;
        boolean meta = false;
        ZipEntry entry;
        while ((entry = zin.getNextEntry()) != null) {
            if (entry.isDirectory()) continue;
            String base = new File(entry.getName()).getName();   // flattened: no path from the zip is ever used
            if (base.isEmpty() || base.startsWith(".")) continue;
            if (++files > MAX_FILES) throw new IOException("the zip holds too many files");
            total += copy(zin, new File(dir, base), MAX_BYTES - total);
            if (base.equals("meta.json")) meta = true;
        }
        if (!meta) throw new IOException("meta.json is missing from the zip");
        JSONObject json;
        try {
            json = new JSONObject(readText(new File(dir, "meta.json")));
        } catch (JSONException e) {
            throw new IOException("meta.json cannot be read");
        }
        String library = json.optString("libraryName", "");
        if (library.isEmpty() || library.indexOf('/') >= 0 || !library.endsWith(".so") || !new File(dir, library).isFile()) {
            throw new IOException("libraryName in meta.json does not name a file of the zip");
        }
        int minApi = json.optInt("minApi", 0);
        if (Build.VERSION.SDK_INT < minApi) throw new IOException("this driver needs Android API " + minApi + " or newer");
        return library;
    }

    private static String displayName(ContentResolver resolver, Uri uri) {
        try (Cursor cursor = resolver.query(uri, new String[] {OpenableColumns.DISPLAY_NAME}, null, null, null)) {
            if (cursor != null && cursor.moveToFirst()) return cursor.getString(0);
        } catch (RuntimeException unknown) {
            // the name is only needed for a single .so file
        }
        return null;
    }

    private static long copy(InputStream in, File out, long limit) throws IOException {
        long n = 0;
        byte[] buffer = new byte[65536];
        try (OutputStream o = new FileOutputStream(out)) {
            int r;
            while ((r = in.read(buffer)) > 0) {
                n += r;
                if (n > limit) throw new IOException("the files are larger than 300 MB");
                o.write(buffer, 0, r);
            }
        }
        out.setReadable(true, false);
        return n;
    }

    private static String readText(File file) throws IOException {
        if (file.length() > 65536) throw new IOException("meta.json is too large");
        byte[] bytes = new byte[(int) file.length()];
        try (InputStream in = new FileInputStream(file)) {
            int n = 0;
            while (n < bytes.length) {
                int r = in.read(bytes, n, bytes.length - n);
                if (r < 0) break;
                n += r;
            }
        }
        return new String(bytes, "UTF-8");
    }

    private static void deleteTree(File file) {
        File[] children = file.listFiles();
        if (children != null) for (File child : children) deleteTree(child);
        file.delete();
    }
}
''', encoding="utf-8")

# ---------------------------------------------------------------------------------------------------------- MenuModel: two new rows
M = JAVA / "MenuModel.java"
edit(M, "ACTION_EXPORT_SAVES = 3, ACTION_IMPORT_SAVES = 4, ACTION_IMPORT_CONFIRMED = 5;",
        "ACTION_EXPORT_SAVES = 3, ACTION_IMPORT_SAVES = 4, ACTION_IMPORT_CONFIRMED = 5,\n            ACTION_IMPORT_DRIVER = 6, ACTION_RESET_DRIVER = 7;")
edit(M, 'TEXT_IMPORT_SAVES = "Import saves";',
        'TEXT_IMPORT_SAVES = "Import saves",\n            TEXT_IMPORT_DRIVER = "Import GPU driver", TEXT_RESET_DRIVER = "Reset GPU driver";')
edit(M, "ROW_EXPORT_SAVES = 3, ROW_IMPORT_SAVES = 4;",
        "ROW_EXPORT_SAVES = 3, ROW_IMPORT_SAVES = 4, ROW_IMPORT_DRIVER = 5, ROW_RESET_DRIVER = 6;")
edit(M, 'rows.add(new Entry(KIND_ACTION, null, ROW_IMPORT_SAVES, group + 1, ""));',
        'rows.add(new Entry(KIND_ACTION, null, ROW_IMPORT_SAVES, group + 1, ""));\n'
        '        rows.add(new Entry(KIND_ACTION, null, ROW_IMPORT_DRIVER, group + 1, ""));\n'
        '        rows.add(new Entry(KIND_ACTION, null, ROW_RESET_DRIVER, group + 1, ""));')
edit(M, "else if (row.action == ROW_IMPORT_SAVES) pending = ACTION_IMPORT_SAVES;",
        "else if (row.action == ROW_IMPORT_SAVES) pending = ACTION_IMPORT_SAVES;\n"
        "            else if (row.action == ROW_IMPORT_DRIVER) pending = ACTION_IMPORT_DRIVER;\n"
        "            else if (row.action == ROW_RESET_DRIVER) pending = ACTION_RESET_DRIVER;")
edit(M, "if (pending == ACTION_EXPORT_SAVES || pending == ACTION_IMPORT_SAVES || pending == ACTION_IMPORT_CONFIRMED) pending = ACTION_NONE;",
        "if (pending == ACTION_EXPORT_SAVES || pending == ACTION_IMPORT_SAVES || pending == ACTION_IMPORT_CONFIRMED\n"
        "                || pending == ACTION_IMPORT_DRIVER || pending == ACTION_RESET_DRIVER) pending = ACTION_NONE;")
edit(M, ": row.action == ROW_IMPORT_SAVES ? TEXT_IMPORT_SAVES : TEXT_SAVE;",
        ": row.action == ROW_IMPORT_SAVES ? TEXT_IMPORT_SAVES\n"
        "                : row.action == ROW_IMPORT_DRIVER ? TEXT_IMPORT_DRIVER : row.action == ROW_RESET_DRIVER ? TEXT_RESET_DRIVER : TEXT_SAVE;")

# ---------------------------------------------------------------------------------------------------------- SettingsPages: help text
edit(JAVA / "SettingsPages.java", "TEXT_IMPORT_SAVES_HELP : TEXT_RESTORE_HELP, MenuScenes.TONE_NORMAL));",
        'TEXT_IMPORT_SAVES_HELP\n'
        '                        : MenuModel.TEXT_IMPORT_DRIVER.equals(label) ? "Pick an AdrenoTools driver: a zip with meta.json, or a single .so file. Close the game first. If the game does not start within 30 seconds, the app turns the driver off by itself."\n'
        '                        : MenuModel.TEXT_RESET_DRIVER.equals(label) ? "Removes the imported driver. The game goes back to the driver that came with the app."\n'
        '                        : TEXT_RESTORE_HELP, MenuScenes.TONE_NORMAL));')

# ---------------------------------------------------------------------------------------------------------- SettingsScreen: the actions
S = JAVA / "SettingsScreen.java"
edit(S, "return saving || savesBusy || addingDlc ||", "return saving || savesBusy || addingDlc || driverBusy ||")
edit(S, "        if (action == MenuModel.ACTION_EXPORT_SAVES || action == MenuModel.ACTION_IMPORT_SAVES || action == MenuModel.ACTION_IMPORT_CONFIRMED) {",
        "        if (action == MenuModel.ACTION_IMPORT_DRIVER || action == MenuModel.ACTION_RESET_DRIVER) {\n"
        "            model.actionTaken();\n"
        "            driverAction(action);\n"
        "            owner.render();\n"
        "            return;\n"
        "        }\n"
        "        if (action == MenuModel.ACTION_EXPORT_SAVES || action == MenuModel.ACTION_IMPORT_SAVES || action == MenuModel.ACTION_IMPORT_CONFIRMED) {")
edit(S, "    void onActivityResult(int requestCode, int resultCode, Intent data) {\n",
        "    void onActivityResult(int requestCode, int resultCode, Intent data) {\n"
        "        if (requestCode == REQUEST_DRIVER) {\n"
        "            driverPicked(resultCode == Activity.RESULT_OK && data != null ? data.getData() : null);\n"
        "            return;\n"
        "        }\n")
edit(S, "    static final int REQUEST_DLC = 0xD1C;", r'''    // ------------------------------------------------------------------------------------------ custom GPU driver

    static final int REQUEST_DRIVER = 0xD21;
    private boolean driverBusy;

    private void driverAction(int action) {
        if (driverBusy) return;
        if (host.gameRunning()) {
            model.note("Close the game first.");
            return;
        }
        if (action == MenuModel.ACTION_RESET_DRIVER) {
            CustomDriver.reset(host.filesDir());
            model.note("The GPU driver is reset. The game uses the driver that came with the app.");
            return;
        }
        host.startForResult(new Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE).setType("*/*")
                .putExtra(Intent.EXTRA_LOCAL_ONLY, true), REQUEST_DRIVER);
    }

    private void driverPicked(final Uri uri) {
        if (uri == null) return;   // closed without a choice: nothing changes
        if (host.gameRunning()) {
            model.note("Close the game first.");
            owner.render();
            return;
        }
        final File filesDir = host.filesDir();
        final ContentResolver resolver = host.activity().getContentResolver();
        final String[] sentence = new String[1];
        driverBusy = true;
        model.note("Importing the GPU driver…");
        owner.render();
        host.background(new Runnable() {
            @Override public void run() {
                sentence[0] = CustomDriver.importFrom(resolver, uri, filesDir);
            }
        }, new Runnable() {
            @Override public void run() {
                driverBusy = false;
                model.note(sentence[0]);
                owner.render();
            }
        });
    }

    static final int REQUEST_DLC = 0xD1C;''')

# ---------------------------------------------------------------------------------------------------------- native loader
edit(JNI, 'const bool on=::access((files+"/private-trace/diag-turnip").c_str(),F_OK)==0;',
        'const bool on=::access((files+"/private-trace/diag-turnip").c_str(),F_OK)==0\n'
        '        || ::access((files+"/custom_driver/active").c_str(),F_OK)==0;   // a driver imported in Settings')

edit(PROBE, "#include <vector>\n", "#include <vector>\n#include <chrono>\n#include <thread>\n")

CHOOSER = r'''// A driver imported in Settings (CustomDriver.java): files/custom_driver/active holds the main library's file name. A start that
// does not live 30 s leaves files/custom_driver/pending behind; the next start then leaves the driver off (active becomes failed).
inline bool customChosen(const std::string& files,std::string& name){
    const std::string dir=files+"/custom_driver/";
    FILE* f=std::fopen((dir+"active").c_str(),"re");
    if(!f)return false;
    char b[256]={};
    const bool got=std::fgets(b,sizeof b,f)!=nullptr;
    std::fclose(f);
    b[std::strcspn(b,"\r\n")]=0;
    if(!got || !b[0] || std::strchr(b,'/'))return false;
    const std::string pending=dir+"pending";
    if(::access(pending.c_str(),F_OK)==0){
        std::rename((dir+"active").c_str(),(dir+"failed").c_str());
        ::unlink(pending.c_str());
        TURNIP_LOG("CUSTOM_DRIVER off result=last-start-did-not-survive");
        return false;
    }
    if(::access((dir+b).c_str(),R_OK)!=0){TURNIP_LOG("CUSTOM_DRIVER off result=library-missing");return false;}
    if(FILE* p=std::fopen(pending.c_str(),"we"))std::fclose(p);
    std::thread([pending]{std::this_thread::sleep_for(std::chrono::seconds(30));::unlink(pending.c_str());}).detach();
    name=b;
    TURNIP_LOG("CUSTOM_DRIVER chosen library=%s",b);
    return true;
}

'''
edit(PROBE, "inline void* runIfAsked(const std::string& files){", CHOOSER + "inline void* runIfAsked(const std::string& files){")

REGION = r'''    std::string drvName=(!hooks.empty() && ::access((hooks+"vulkan.adreno.so").c_str(),R_OK)==0)?"vulkan.adreno.so":"libvulkan_freedreno.so";
    const bool custom=customChosen(files,drvName);   // Settings > Import GPU driver
    const char* drv=drvName.c_str();
    const bool packaged=custom || (!hooks.empty() && ::access((hooks+drv).c_str(),R_OK)==0);
    const std::string driverDir=custom?files+"/custom_driver/":(packaged?hooks:files+"/turnip/"); // must end in '/': adrenotools concatenates dir + name
    const bool present=::access((driverDir+drv).c_str(),R_OK)==0;
'''
edit_re(PROBE,
        r'(?:    const char\* drv=[^\n]*\n)?    const bool packaged=[^\n]*\n    const std::string driverDir=[^\n]*\n    const bool present=[^\n]*\n',
        REGION)
edit_re(PROBE, r'(?<=\n {12})(?:drv|"libvulkan_freedreno\.so"),nullptr,nullptr\);', "drv,nullptr,nullptr);")

print("Custom GPU driver picker applied.")
