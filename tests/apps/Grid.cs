using System; using System.Drawing; using System.Threading; using System.Windows.Forms;
class P { [STAThread] static void Main(){ Application.EnableVisualStyles(); var f=new Form{Text="Grid App",Width=600,Height=460};
 var g=new DataGridView{Name="gridOrders",Dock=DockStyle.Top,Height=160,AllowUserToAddRows=false}; g.Columns.Add("id","Order"); g.Columns.Add("amt","Amount");
 for(int i=0;i<40;i++) g.Rows.Add("SO-"+i,(i*10).ToString()); f.Controls.Add(g);
 var v=new ListView{Name="lvVirtual",View=View.Details,VirtualMode=true,VirtualListSize=3000,Top=170,Width=250,Height=100}; v.Columns.Add("N",90); v.RetrieveVirtualItem+=(s,e)=>e.Item=new ListViewItem("row "+e.ItemIndex); f.Controls.Add(v);
 var t=new TreeView{Name="tree",Top=170,Left=260,Width=250,Height=100}; var n=t.Nodes.Add("Assets"); n.Nodes.Add("Cash"); f.Controls.Add(t);
 var num=new NumericUpDown{Name="numQty",Top=280,Left=100}; f.Controls.Add(new Label{Text="Qty:",Top=282,Left=10,Width=80}); f.Controls.Add(num);
 var dt=new DateTimePicker{Name="dtDue",Top=310,Left=100}; f.Controls.Add(new Label{Text="Due:",Top=312,Left=10,Width=80}); f.Controls.Add(dt);
 var r1=new RadioButton{Text="Cash basis",Name="rbCash",Top=340,Left=10,Checked=true}; var r2=new RadioButton{Text="Accrual",Name="rbAcc",Top=340,Left=150}; f.Controls.Add(r1); f.Controls.Add(r2);
 var b=new Button{Text="Save",Name="btnSave",Top=370,Left=10}; b.Click+=(s,e)=>{Thread.Sleep(1500);MessageBox.Show("Not saved: period is closed.");}; f.Controls.Add(b);
 var b2=new Button{Text="Apply",Name="btnApply",Top=370,Left=100}; b2.Click+=(s,e)=>MessageBox.Show("Untitled refusal"); f.Controls.Add(b2);
 var ms=new MenuStrip(); int hits=0; var top=new ToolStripMenuItem("Refresh"); top.Click+=(s,e)=>f.Text="Grid App - "+(++hits); ms.Items.Add(top); f.Controls.Add(ms); f.MainMenuStrip=ms; Application.Run(f);} }
