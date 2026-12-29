package m52copilot;

import com.efiAnalytics.plugin.ApplicationPlugin;
import com.efiAnalytics.plugin.ecu.ControllerAccess;
import javax.swing.JComponent;

/** Entry point TunerStudio loads. Tools → M52 Co-Pilot. */
public final class CoPilotPlugin implements ApplicationPlugin {
    static final String VERSION = "2.4.1";
    private Cockpit screen;
    private TsEcu ecu;
    private Session live;

    @Override public String getIdName() { return "m52CoPilot"; }

    @Override public int getPluginType() { return PERSISTENT_DIALOG_PANEL; }

    @Override public String getDisplayName() { return "M52 Co-Pilot"; }

    @Override public String getDescription() { return "Acerto ao vivo e guiado da VE para o M52 com ITB. Grava em RAM (±8% por base); Burn só pelo botão, parado."; }

    @Override public boolean displayPlugin(String signature) { return signature == null || signature.toLowerCase().startsWith("speeduino"); }

    @Override public boolean isMenuEnabled() { return true; }

    @Override public String getAuthor() { return "Donvitoi"; }

    @Override public String getHelpUrl() { return "https://github.com/Donvitoi/m52-speeduino-itb-copilot"; }

    @Override public String getVersion() { return VERSION; }

    @Override public double getRequiredPluginSpec() { return 1.0; }

    /** Called every time the window opens. What was learnt before it was closed is kept while the project is the same. */
    @Override public void initialize(ControllerAccess access) {
        Cockpit c = screen();
        try {
            if (live != null && ecu.same(access)) live.wake();
            else {
                if (live != null) live.stop();
                live = null;
                ecu = new TsEcu(access);
                java.nio.file.Path storePath = java.awt.GraphicsEnvironment.isHeadless() || Boolean.getBoolean("m52copilot.noPersist")
                        ? null
                        : StateStore.defaultPath(ConfigFingerprint.of(ecu));
                live = new Session(Session.Kind.LIVE, ecu, storePath);
                live.start();
            }
            ecu.connect(live::feed);
            c.attach(live, ecu);
        } catch (Throwable e) {
            if (live != null) live.stop();
            live = null;
            c.fail(e);
        }
    }

    @Override public JComponent getPluginPanel() { return screen(); }

    private Cockpit screen() {
        if (screen == null) screen = new Cockpit();
        return screen;
    }

    @Override public void close() {
        if (ecu != null) ecu.disconnect();
        if (live != null) live.sleep();
        if (screen != null) screen.closed();
    }
}
