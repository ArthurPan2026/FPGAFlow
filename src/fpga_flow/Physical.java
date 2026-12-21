// Isolated source-mode adapter. All paths are relative to a private working directory.
import com.xilinx.rapidwright.design.*;
import com.xilinx.rapidwright.device.*;
import com.xilinx.rapidwright.edif.*;
import com.xilinx.rapidwright.util.FileTools;
import java.io.*;
import java.nio.file.*;
import java.util.*;

public class Physical {
    static String pin(SitePinInst p) {
        return p == null || p.getSite() == null ? "" : p.getSite().getName() + "/" + p.getName();
    }
    static void row(BufferedWriter out, String... fields) throws IOException {
        String line = String.join("\t", fields);
        if (line.indexOf('\n') >= 0 || line.indexOf('\r') >= 0)
            throw new IOException("Unsupported control character");
        out.write(line);
        out.newLine();
    }
    public static void main(String[] args) throws Exception {
        Design.setAutoGenerateReadableEdif(false);
        FileTools.setOverrideDataFileDownload(true);
        Design design = null;
        EDIFNetlist edif;
        if (args[0].equals("physical")) {
            design = Design.readCheckpoint("input.dcp", "netlist.edf");
            edif = design.getNetlist();
        } else {
            edif = EDIFTools.readEdifFile("netlist.edf");
        }
        if (!edif.getTopCell().getName().equals(args[1]))
            throw new IOException("Top mismatch: " + edif.getTopCell().getName());
        try (var out = Files.newBufferedWriter(Path.of("leaves.tsv"))) {
            for (EDIFHierCellInst inst : edif.getAllLeafHierCellInstances(true))
                row(out, inst.getFullHierarchicalInstName(), inst.getCellType().getName());
        }
        if (design != null) {
            if (!args[2].equalsIgnoreCase(design.getPartName()))
                throw new IOException("Part mismatch: " + design.getPartName());
            try (var out = Files.newBufferedWriter(Path.of("physical.tsv"))) {
                for (Net net : design.getNets()) {
                    int minX = Integer.MAX_VALUE, maxX = -1, minY = Integer.MAX_VALUE, maxY = -1;
                    Set<String> regions = new TreeSet<>();
                    String sample = "";
                    for (SitePinInst p : net.getPins()) {
                        if (p.getSite() == null) continue;
                        if (!p.isOutPin() && sample.isEmpty()) sample = pin(p);
                        Tile tile = p.getSite().getTile();
                        minX = Math.min(minX, tile.getColumn());
                        maxX = Math.max(maxX, tile.getColumn());
                        minY = Math.min(minY, tile.getRow());
                        maxY = Math.max(maxY, tile.getRow());
                        if (tile.getClockRegion() != null)
                            regions.add(tile.getClockRegion().getName());
                    }
                    int span = maxX < 0 ? -1 : (maxX-minX) + (maxY-minY);
                    row(out, net.getName(), Integer.toString(net.getFanOut()),
                        Integer.toString(net.getPIPs().size()), Integer.toString(span),
                        String.join(",", regions), pin(net.getSource()), sample, net.getType().toString());
                }
            }
        }
        System.out.println("FPGA_FLOW_RW_DONE");
    }
}
