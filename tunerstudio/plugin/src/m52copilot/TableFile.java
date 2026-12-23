package m52copilot;

import java.util.Date;

/** TunerStudio .table text (VE Table → File → Import table). */
final class TableFile {
    private TableFile() { }

    static String ve(Grid g, String note) {
        StringBuilder b = new StringBuilder("<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"no\"?>\n<tableData xmlns=\"http://www.EFIAnalytics.com/:table\">\n<bibliography author=\"M52 Co-Pilot\" company=\"" + note.replaceAll("[\"<>&]", "") + "\" writeDate=\"" + new Date() + "\"/>\n<versionInfo fileFormat=\"1.0\"/>\n");
        b.append("<table cols=\"").append(g.cols()).append("\" rows=\"").append(g.rows()).append("\">\n<xAxis cols=\"").append(g.cols()).append("\" name=\"rpm\">\n");
        for (double v : g.rpm) b.append("         ").append((int) v).append(" \n");
        b.append("      </xAxis>\n<yAxis name=\"fuelLoad\" rows=\"").append(g.rows()).append("\">\n");
        for (double v : g.load) b.append("         ").append((int) v).append(" \n");
        b.append("      </yAxis>\n<zValues cols=\"").append(g.cols()).append("\" rows=\"").append(g.rows()).append("\">\n");
        for (double[] row : g.v) {
            b.append("         ");
            for (double v : row) b.append(v).append(' ');
            b.append("\n");
        }
        return b.append("      </zValues>\n</table>\n</tableData>\n").toString();
    }
}
