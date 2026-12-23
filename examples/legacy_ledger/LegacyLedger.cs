// LegacyLedger: a small WinForms program that stands in for a legacy line-of-business app.
// Built with the C# 5 compiler that ships in Windows. Define V2 to build the "updated" release,
// which renames controls, drops a field, adds a field and rewords a menu - what vendors do to integrations.
using System;
using System.Collections.Generic;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.Reflection;
using System.Windows.Forms;

[assembly: AssemblyTitle("LegacyLedger")]
[assembly: AssemblyProduct("Legacy Ledger")]
[assembly: AssemblyCompany("Iron Translator Examples")]
#if V2
[assembly: AssemblyVersion("2.0.0.0")]
[assembly: AssemblyFileVersion("2.0.0.0")]
#else
[assembly: AssemblyVersion("1.0.0.0")]
[assembly: AssemblyFileVersion("1.0.0.0")]
#endif

class Dialog : Form {
    public Dialog(string title, int w, int h) {
        Text = title; ClientSize = new Size(w, h); FormBorderStyle = FormBorderStyle.FixedDialog;
        MaximizeBox = false; MinimizeBox = false; ShowInTaskbar = false; StartPosition = FormStartPosition.CenterParent;
    }
    public void AddButton(string name, string text, DialogResult r, int x, int y) {
        Button b = new Button(); b.Name = name; b.Text = text; b.DialogResult = r; b.SetBounds(x, y, 80, 26);
        Controls.Add(b);
        if (r == DialogResult.Cancel) CancelButton = b;
    }
}

class MainForm : Form {
    readonly string dataFile;
    TextBox id, name, amount, extra; ComboBox state; CheckBox active; ListView list; ToolStripStatusLabel status; TabControl tabs;

    public MainForm(string dataDir) {
        dataFile = Path.Combine(dataDir, "ledger.tsv");
        Text = "Legacy Ledger"; Name = "MainForm"; ClientSize = new Size(640, 420);
        StartPosition = FormStartPosition.Manual; Location = new Point(60, 60);
        BuildTabs(); BuildMenu(); BuildStatus(); LoadRows();
    }

    void BuildMenu() {
        MenuStrip m = new MenuStrip(); m.Name = "mainMenu";
        ToolStripMenuItem file = new ToolStripMenuItem("&File");
        file.DropDownItems.Add("&Preferences...", null, delegate { Preferences(); });
        file.DropDownItems.Add("&Refresh List", null, delegate { LoadRows(); });
        file.DropDownItems.Add("E&xit", null, delegate { Close(); });
#if V2
        ToolStripMenuItem rep = new ToolStripMenuItem("Re&porting");
#else
        ToolStripMenuItem rep = new ToolStripMenuItem("&Reports");
#endif
        rep.DropDownItems.Add("&Trial Balance...", null, delegate { TrialBalance(); });
        rep.DropDownItems.Add("&Transmit to Bank", null, delegate { File.WriteAllText(dataFile + ".transmitted", "sent"); });
        ToolStripMenuItem help = new ToolStripMenuItem("&Help");
        help.DropDownItems.Add("&About...", null, delegate { About(); });
        m.Items.Add(file); m.Items.Add(rep); m.Items.Add(help);
        MainMenuStrip = m; Controls.Add(m);
    }

    void BuildStatus() {
        StatusStrip s = new StatusStrip(); s.Name = "statusBar"; status = new ToolStripStatusLabel("Ready"); s.Items.Add(status); Controls.Add(s);
    }

    T Field<T>(Control parent, T c, string ctlName, string label, int row) where T : Control {
        Label l = new Label(); l.Text = label; l.Name = "lbl" + ctlName; l.SetBounds(16, 20 + row * 34, 110, 20);
        c.Name = ctlName; c.SetBounds(130, 18 + row * 34, 220, 22);
        parent.Controls.Add(l); parent.Controls.Add(c); return c;
    }

    void BuildTabs() {
        tabs = new TabControl(); tabs.Name = "tabs"; tabs.Dock = DockStyle.Fill;
        TabPage clients = new TabPage("Clients"); clients.Name = "tabClients";
        list = new ListView(); list.Name = "lvClients"; list.View = View.Details; list.FullRowSelect = true;
        list.SetBounds(12, 12, 590, 280);
        list.Columns.Add("Client ID", 90); list.Columns.Add("Name", 180); list.Columns.Add("Amount", 90);
        list.Columns.Add("State", 60); list.Columns.Add("Active", 60);
        Button del = new Button(); del.Name = "btnDelete"; del.Text = "Delete Client"; del.SetBounds(12, 300, 110, 26);
        del.Click += delegate { foreach (ListViewItem i in list.SelectedItems) list.Items.Remove(i); SaveRows(); File.WriteAllText(dataFile + ".deleted", "x"); };
        clients.Controls.Add(list); clients.Controls.Add(del);

        TabPage entry = new TabPage("Entry"); entry.Name = "tabEntry";
        id = Field(entry, new TextBox(), "txtClientId", "Client ID:", 0);
#if V2
        name = Field(entry, new TextBox(), "txtClientName", "Client Name:", 1);
#else
        name = Field(entry, new TextBox(), "txtName", "Name:", 1);
#endif
        amount = Field(entry, new TextBox(), "txtAmount", "Amount:", 2);
        state = Field(entry, new ComboBox(), "cboState", "State:", 3);
        state.DropDownStyle = ComboBoxStyle.DropDownList; state.Items.AddRange(new object[] { "CA", "NY", "TX", "WA" }); state.SelectedIndex = 0;
#if V2
        extra = Field(entry, new TextBox(), "txtEmail", "Email:", 4);
#else
        extra = Field(entry, new TextBox(), "txtMemo", "Memo:", 4);
#endif
        active = new CheckBox(); active.Name = "chkActive"; active.Text = "Active"; active.Checked = true; active.SetBounds(130, 190, 120, 22); entry.Controls.Add(active);
        Button save = new Button();
#if V2
        save.Name = "btnSaveClient"; save.Text = "Save Client"; save.SetBounds(230, 224, 90, 26);
#else
        save.Name = "btnSave"; save.Text = "Save"; save.SetBounds(130, 224, 80, 26);
#endif
        save.Click += delegate { SaveClient(); }; entry.Controls.Add(save);
        tabs.TabPages.Add(clients); tabs.TabPages.Add(entry); Controls.Add(tabs);
    }

    void SaveClient() {
        decimal amt;
        if (id.Text.Length == 0 || id.Text.Length > 8) { MessageBox.Show(this, "Client ID must be 1 to 8 characters.", "Validation"); return; }
        if (!decimal.TryParse(amount.Text, NumberStyles.Number, CultureInfo.InvariantCulture, out amt)) { MessageBox.Show(this, "Amount must be a number.", "Validation"); return; }
        ListViewItem item = null;
        foreach (ListViewItem i in list.Items) if (i.Text == id.Text) item = i;
        if (item != null) list.Items.Remove(item);
        AddRow(new[] { id.Text, name.Text, amt.ToString(CultureInfo.InvariantCulture), (string)state.SelectedItem, active.Checked ? "Yes" : "No" });
        SaveRows(); status.Text = "Saved " + id.Text;
    }

    void AddRow(string[] cells) { list.Items.Add(new ListViewItem(cells)); }

    void SaveRows() {
        List<string> lines = new List<string>();
        foreach (ListViewItem i in list.Items) {
            string[] c = new string[5]; for (int k = 0; k < 5; k++) c[k] = i.SubItems[k].Text; lines.Add(string.Join("\t", c));
        }
        File.WriteAllLines(dataFile, lines.ToArray());
    }

    void LoadRows() {
        list.Items.Clear();
        if (File.Exists(dataFile)) foreach (string l in File.ReadAllLines(dataFile)) AddRow(l.Split('\t'));
        else { AddRow(new[] { "ACME", "Acme Hardware", "1250.5", "CA", "Yes" }); AddRow(new[] { "BOLT", "Bolt Freight", "90", "TX", "No" }); }
        if (status != null) status.Text = "Ready";
    }

    void Preferences() {
        Dialog d = new Dialog("Preferences", 360, 170);
        TextBox company = Field(d, new TextBox(), "txtCompany", "Company:", 0); company.Text = "Iron Demo Co";
        CheckBox backup = new CheckBox(); backup.Name = "chkBackup"; backup.Text = "Back up on exit"; backup.SetBounds(130, 56, 200, 22); d.Controls.Add(backup);
        d.AddButton("btnOk", "OK", DialogResult.OK, 170, 120); d.AddButton("btnCancel", "Cancel", DialogResult.Cancel, 260, 120);
        d.ShowDialog(this); d.Dispose();
    }

    void TrialBalance() {
        Dialog d = new Dialog("Trial Balance", 380, 230);
        ListView lv = new ListView(); lv.Name = "lvTrial"; lv.View = View.Details; lv.SetBounds(12, 12, 350, 160);
        lv.Columns.Add("Account", 200); lv.Columns.Add("Balance", 120);
        decimal total = 0;
        foreach (ListViewItem i in list.Items) { total += decimal.Parse(i.SubItems[2].Text, CultureInfo.InvariantCulture); lv.Items.Add(new ListViewItem(new[] { i.SubItems[1].Text, i.SubItems[2].Text })); }
        lv.Items.Add(new ListViewItem(new[] { "TOTAL", total.ToString(CultureInfo.InvariantCulture) }));
        d.Controls.Add(lv); d.AddButton("btnClose", "Close", DialogResult.Cancel, 280, 190);
        d.ShowDialog(this); d.Dispose();
    }

    void About() {
        Dialog d = new Dialog("About Legacy Ledger", 300, 110);
        Label l = new Label(); l.Text = "Legacy Ledger " + Application.ProductVersion; l.SetBounds(16, 16, 260, 20); d.Controls.Add(l);
        d.AddButton("btnClose", "Close", DialogResult.Cancel, 200, 70); d.ShowDialog(this); d.Dispose();
    }

    public void SignIn() {
        Dialog d = new Dialog("Sign In", 320, 130);
        TextBox pw = Field(d, new TextBox(), "txtPassword", "Password:", 0); pw.UseSystemPasswordChar = true;
        d.AddButton("btnSignIn", "Sign In", DialogResult.OK, 200, 80); d.ShowDialog(this); d.Dispose();
    }
}

static class Program {
    [STAThread] static void Main(string[] args) {
        string dir = null; bool signIn = false;
        for (int i = 0; i < args.Length; i++) { if (args[i] == "--data" && i + 1 < args.Length) dir = args[++i]; if (args[i] == "--sign-in") signIn = true; }
        if (dir == null) dir = Path.Combine(Path.GetTempPath(), "LegacyLedger");
        Directory.CreateDirectory(dir);
        Application.EnableVisualStyles();
        MainForm f = new MainForm(dir);
        if (signIn) f.Shown += delegate { f.SignIn(); };
        Application.Run(f);
    }
}
