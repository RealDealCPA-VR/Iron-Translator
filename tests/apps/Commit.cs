// A program that takes in a field's value only when the focus leaves it, as data-bound WinForms fields do.
using System;
using System.Windows.Forms;

class Record { public string Name { get; set; } }

static class Program
{
    [STAThread]
    static void Main()
    {
        var record = new Record { Name = "old" };
        var form = new Form { Text = "Commit App", Width = 500, Height = 320 };
        var tabs = new TabControl { Dock = DockStyle.Fill, Appearance = TabAppearance.Buttons };
        var entry = new TabPage("Entry");
        var other = new TabPage("Other");
        var bar = new StatusStrip();
        var said = new ToolStripStatusLabel();
        bar.Items.Add(said);

        var name = new TextBox { Name = "txtName", Top = 10, Left = 90 };
        name.DataBindings.Add("Text", record, "Name");
        name.Validating += (s, e) =>
        {
            if (name.Text != "bad") return;
            MessageBox.Show("That name is not allowed.", "Check");
            e.Cancel = true;
        };
        var date = new TextBox { Name = "txtDate", Top = 40, Left = 90 };
        date.Leave += (s, e) => { DateTime d; if (!DateTime.TryParse(date.Text, out d)) date.Text = ""; };
        var save = new Button { Name = "btnSave", Text = "Save", Top = 80, Left = 90 };
        save.Click += (s, e) => said.Text = "Saved " + record.Name;

        entry.Controls.AddRange(new Control[] {
            new Label { Text = "Name:", Top = 13, Left = 10, Width = 70 }, name,
            new Label { Text = "Date:", Top = 43, Left = 10, Width = 70 }, date, save });
        other.Controls.Add(new CheckBox { Name = "chkOther", Text = "Other setting" });
        tabs.TabPages.AddRange(new[] { other, entry });
        form.Controls.AddRange(new Control[] { tabs, bar });
        Application.Run(form);
    }
}
