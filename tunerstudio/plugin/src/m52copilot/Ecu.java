package m52copilot;

/** What the Co-Pilot needs from an ECU connection. TunerStudio, the simulator and a recorded log all implement it. */
interface Ecu {
    /** True while realtime data is flowing from a controller. */
    boolean online();

    boolean has(String name);

    /** Rows = load, low first; columns = RPM. */
    double[][] table(String name) throws Exception;

    double[] array(String name) throws Exception;

    double scalar(String name) throws Exception;

    String option(String name) throws Exception;

    void setTable(String name, double[][] values) throws Exception;

    void setArray(String name, double[] values) throws Exception;

    void setScalar(String name, double value) throws Exception;

    void setOption(String name, String value) throws Exception;

    /** Thrown when a write/burn task already started on the EDT before timing out; remote outcome is unknown. */
    final class MaybeSentException extends IllegalStateException {
        MaybeSentException(String msg, Throwable cause) { super(msg, cause); }
    }

    /** True if this controller supports an explicit operator-triggered Burn command. */
    default boolean canBurn() { return false; }

    /** True if the controller publishes the optional {@code burnPending} channel. */
    default boolean hasBurnPending() { return false; }

    /** Sends an explicit Burn command to persist RAM changes to ECU EEPROM/Flash. Never called automatically. */
    default void burn() throws Exception { throw new UnsupportedOperationException("Burn indisponível nesta fonte."); }

    /** Negotiated firmware capability profile (fail-closed when unknown). */
    default FirmwareCaps caps() { return FirmwareCaps.V3_0_AVR; }

    /** Called often by the worker thread; lets an implementation finish pending records. */
    default void tick() { }

    interface Step { void run() throws Exception; }

    /** Several writes as one step that closing the window cannot cut in half. {@code evenClosed} is for putting things back. */
    default void atomic(boolean evenClosed, Step all) throws Exception { all.run(); }

    /** Cancels any queued EDT writes (e.g. after timeout or emergency disarm) so stale RAM writes never land late. */
    default void cancelPending() { }

    /** Data arrives but this program cannot use it: the reason, or empty. */
    default String trouble() { return ""; }

    /** Data arrives although the application says no controller is connected: most likely a log being played back. */
    default boolean replay() { return false; }

    /**
     * Compares records with the table read in every orientation it could be stored in. 1: only the present one explains them; 2: only another
     * one does, and it is used from now on; 0: they do not tell yet, as with an engine idling where two orientations hold the same value.
     */
    default int orient(java.util.List<Frame> recent) throws Exception { return 1; }

    /** Records at different operating points that {@link #orient} needs to be worth asking. */
    default int points() { return 1; }

    /** Short name shown to the operator. */
    String label();
}
