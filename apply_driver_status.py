#!/usr/bin/env python3
"""Second patch (run AFTER apply_driver_picker.py): shows which GPU driver the game used at its last start.
The native loader writes files/driver_status.txt at each start; Settings shows it under Import/Reset GPU driver.
Run from the repository root. Safe to run twice."""
import pathlib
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


cd = JAVA / "CustomDriver.java"
if not cd.exists():
    fail("run apply_driver_picker.py first (CustomDriver.java is missing)")
if "lastStatus" in cd.read_text(encoding="utf-8"):
    print("Already applied: nothing to do.")
    sys.exit(0)

# ------------------------------------------------------------------------------------------------ Java: read the status file
edit(cd, "    private CustomDriver() {}\n", r'''    private CustomDriver() {}

    private static volatile String status = "Not known yet. Start the game once.";

    /** What the game's loader wrote at the last start (files/driver_status.txt). */
    static String lastStatus() {
        return status;
    }

    /** Re-reads files/driver_status.txt. Cheap: one short line. */
    static void refreshStatus(File filesDir) {
        String text = "Not known yet. Start the game once.";
        try (InputStream in = new FileInputStream(new File(filesDir, "driver_status.txt"))) {
            byte[] buffer = new byte[512];
            int n = in.read(buffer);
            if (n > 0) {
                String line = new String(buffer, 0, n, "UTF-8").trim();
                int cut = line.indexOf('\n');
                if (cut >= 0) line = line.substring(0, cut).trim();
                if (!line.isEmpty()) text = line;
            }
        } catch (IOException | RuntimeException e) {
            // no file yet: keep the default sentence
        }
        status = text;
    }
''')

edit(JAVA / "SettingsPages.java", ": TEXT_RESTORE_HELP, MenuScenes.TONE_NORMAL));",
     ': TEXT_RESTORE_HELP, MenuScenes.TONE_NORMAL));\n'
     '                if (MenuModel.TEXT_IMPORT_DRIVER.equals(label) || MenuModel.TEXT_RESET_DRIVER.equals(label)) {\n'
     '                    lines.add(new MenuScenes.Line("Used at the last start: " + CustomDriver.lastStatus(), MenuScenes.TONE_NORMAL));\n'
     '                }')

S = JAVA / "SettingsScreen.java"
edit(S, "        final int ticket = ++loads;\n        final File filesDir = host.filesDir();\n",
     "        final int ticket = ++loads;\n        final File filesDir = host.filesDir();\n        CustomDriver.refreshStatus(filesDir);\n")
edit(S, "            CustomDriver.reset(host.filesDir());\n",
     "            CustomDriver.reset(host.filesDir());\n            CustomDriver.refreshStatus(host.filesDir());\n")

# ------------------------------------------------------------------------------------------------ native: write the status
edit(PROBE, "#include <vector>\n", "#include <vector>\n#include <cstdio>\n")
edit(PROBE, "// A driver imported in Settings (CustomDriver.java):", r'''// files/driver_status.txt: one line for Settings (CustomDriver.refreshStatus). Written whole, then renamed into place.
inline std::string& customNote(){static std::string s;return s;}
inline std::string withNote(std::string s){if(!customNote().empty())s+=" - "+customNote();return s;}
inline void writeStatus(const std::string& files,const std::string& text){
    const std::string tmp=files+"/driver_status.tmp",dst=files+"/driver_status.txt";
    if(FILE* f=std::fopen(tmp.c_str(),"we")){
        std::fputs((text+"\n").c_str(),f);std::fclose(f);
        std::rename(tmp.c_str(),dst.c_str());}
}

// A driver imported in Settings (CustomDriver.java):''')
edit(PROBE, 'TURNIP_LOG("CUSTOM_DRIVER off result=last-start-did-not-survive");',
     'TURNIP_LOG("CUSTOM_DRIVER off result=last-start-did-not-survive");\n'
     '        customNote()="The imported driver did not survive its last start and was turned off.";')
edit(PROBE, 'TURNIP_LOG("CUSTOM_DRIVER off result=library-missing");return false;}',
     'TURNIP_LOG("CUSTOM_DRIVER off result=library-missing");customNote()="The imported driver file is missing.";return false;}')
edit(PROBE, '{TURNIP_LOG("TURNIP_OPEN result=no-hook-dir");return nullptr;}',
     '{TURNIP_LOG("TURNIP_OPEN result=no-hook-dir");writeStatus(files,withNote("System driver (the app\'s driver files could not be used)"));return nullptr;}')
edit(PROBE, '{TURNIP_LOG("TURNIP_OPEN result=no-driver-file");return nullptr;}',
     '{TURNIP_LOG("TURNIP_OPEN result=no-driver-file");writeStatus(files,withNote("System driver (no driver file found)"));return nullptr;}')
edit(PROBE, '    TURNIP_LOG("TURNIP_DONE ms=%.1f adreno_mapped_after',
     '''    {   // what the player sees in Settings: a handle alone does not prove the driver loaded, so the library must also be mapped
        const bool loaded=handle && mapped(drv);
        const bool turnip=std::strcmp(drv,"libvulkan_freedreno.so")==0;
        std::string line;
        if(custom)line=loaded?std::string("Imported driver ")+drv:std::string("System driver (imported driver ")+drv+" did not load)";
        else if(!loaded)line="System driver (the bundled driver did not load)";
        else if(turnip)line="Turnip driver bundled with the app";
        else line=std::string("Qualcomm driver bundled with the app (")+drv+")";
        writeStatus(files,withNote(line));
    }
    TURNIP_LOG("TURNIP_DONE ms=%.1f adreno_mapped_after''')
edit(JNI, "    if(!choice.turnip)return nullptr;\n",
     '''    if(!choice.turnip){
        const std::string tmp=files+"/driver_status.tmp";   // Settings shows this line (CustomDriver.refreshStatus)
        if(FILE* f=std::fopen(tmp.c_str(),"we")){
            std::fprintf(f,"System driver (%s)\\n",choice.reason);std::fclose(f);
            std::rename(tmp.c_str(),(files+"/driver_status.txt").c_str());}
        return nullptr;
    }
''')

print("Driver status display applied.")
