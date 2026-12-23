using System; using System.Collections.Generic; using System.Windows; using System.Windows.Controls; using System.Windows.Data; using System.Windows.Automation;
class Row{public string Id{get;set;} public string Amt{get;set;}}
class P { static T N<T>(T c,string id) where T:FrameworkElement{ c.Name=id; AutomationProperties.SetAutomationId(c,id); return c;}
 [STAThread] static void Main(){ var w=new Window{Title="Wpf App",Width=620,Height=480}; var dock=new DockPanel(); var m=new Menu(); var file=new MenuItem{Header="_File"}; var pr=new MenuItem{Header="Options..."};
 pr.Click+=(s,e)=>{var d=new Window{Title="Options",Width=250,Height=150,Owner=w}; var sp=new StackPanel(); sp.Children.Add(new Label{Content="Path:"}); sp.Children.Add(N(new TextBox{Text="c"},"txtPath")); sp.Children.Add(new Button{Content="OK"}); d.Content=sp; d.ShowDialog();};
 file.Items.Add(pr); file.Items.Add(new MenuItem{Header="Exit"}); m.Items.Add(file); DockPanel.SetDock(m,Dock.Top); dock.Children.Add(m);
 var tabs=new TabControl(); var a=new StackPanel(); a.Children.Add(new Label{Content="Name:"}); a.Children.Add(N(new TextBox(),"txtName")); var cb=N(new ComboBox(),"cbState"); foreach(var x in new[]{"CA","NY"}) cb.Items.Add(x); cb.SelectedIndex=0; a.Children.Add(cb); a.Children.Add(N(new CheckBox{Content="Active"},"chk"));
 var sl=N(new Slider{Maximum=10},"sld"); a.Children.Add(sl);
 var b=N(new Button{Content="Save"},"btnSave"); b.Click+=(s,e)=>MessageBox.Show(w,"Saved it"); a.Children.Add(b);
 var lv=N(new ListView{Height=150},"lvRows"); var gv=new GridView(); gv.Columns.Add(new GridViewColumn{Header="Order",DisplayMemberBinding=new Binding("Id")}); gv.Columns.Add(new GridViewColumn{Header="Amount",DisplayMemberBinding=new Binding("Amt")}); lv.View=gv; var L=new List<Row>(); for(int i=0;i<500;i++)L.Add(new Row{Id="SO-"+i,Amt=""+i}); lv.ItemsSource=L;
 var dg=N(new DataGrid{Height=150,ItemsSource=L,IsReadOnly=true},"dgRows"); var c=new StackPanel(); c.Children.Add(lv); c.Children.Add(dg);
 tabs.Items.Add(new TabItem{Header="Entry",Content=a}); tabs.Items.Add(new TabItem{Header="Orders",Content=c}); dock.Children.Add(tabs); w.Content=dock; new Application().Run(w);} }
