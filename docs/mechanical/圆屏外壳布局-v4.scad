// Livis HL v4 — 可调整的布局模型，非可直接打印的外壳。
// 坐标：X 左右，Y 前后（负 Y 为正面），Z 向上；单位 mm。
// “5 mm”暂定义为屏幕最低点与水平 PCB 上表面之间的垂直距离。
// 用户实物需核对该定义、屏幕/PCB方向、排线、接口和所有元件的真实包络。
$fn = 120;
shell_width = 90;
shell_depth = 75;
shell_height = 90;
shell_wall = 2.2;
screen_diameter = 66;
screen_active_diameter = 52.92;
screen_thickness = 3.31;
pcb_diameter = 55;
pcb_thickness = 1.6;
pcb_top_z = 16;
screen_edge_gap = 5;
screen_front_y = -shell_depth/2 + 5;
screen_center_z = pcb_top_z + screen_edge_gap + screen_diameter/2;
speaker_diameter = 28;
speaker_thickness = 5.2;
show_shell = true;
show_electronics = true;

// 后半壳用剖切方式观察；不包含接合、支撑、孔位或可制造开口。
module concept_shell() {
  color([0.91,0.84,0.75,0.32]) difference() {
    intersection() {
      translate([0,0,shell_height/2]) scale([shell_width/2,shell_depth/2,shell_height/2]) sphere(r=1);
      translate([-shell_width,-shell_depth,0]) cube([2*shell_width,2*shell_depth,shell_height]);
    }
    translate([0,0,shell_height/2]) scale([(shell_width-2*shell_wall)/2,(shell_depth-2*shell_wall)/2,(shell_height-2*shell_wall)/2]) sphere(r=1);
    // 正面开大窗，以便观察布局；非最终屏幕固定结构。
    translate([-shell_width,-shell_depth,-1]) cube([2*shell_width,shell_depth,2*shell_height]);
  }
}
module round_screen() {
  // 圆形外轮廓作为假设；66 mm 实际轮廓与厚度均待实测。
  color([0.25,0.22,0.20]) translate([0,screen_front_y,screen_center_z]) rotate([90,0,0]) cylinder(d=screen_diameter,h=screen_thickness,center=true);
  color([1,0.96,0.90]) translate([0,screen_front_y-screen_thickness/2-0.1,screen_center_z]) rotate([90,0,0]) cylinder(d=screen_active_diameter,h=0.2,center=true);
}
module board() {
  color([0.12,0.48,0.35]) translate([0,0,pcb_top_z-pcb_thickness]) cylinder(d=pcb_diameter,h=pcb_thickness);
  // Type-C 示意仅表达向后；板上实际接口相对 PCB 边缘与高度待测。
  color([0.70,0.70,0.70]) translate([-4.5,pcb_diameter/2-2,pcb_top_z]) cube([9,7,3.5]);
  // 电源键在俯视约 1 点，大小、按压方向均仅示意。
  color([0.15,0.15,0.15]) translate([pcb_diameter*0.25,pcb_diameter*0.43,pcb_top_z]) cube([4,3,2],center=true);
}
module speaker() {
  // 位于后上方，位置仅为占位，须避开 Type-C 插头和线材。
  color([0.55,0.43,0.35,0.75]) translate([0,shell_depth/2-8,screen_center_z+8]) rotate([90,0,0]) cylinder(d=speaker_diameter,h=speaker_thickness,center=true);
}
if (show_shell) concept_shell();
if (show_electronics) {round_screen(); board(); speaker();}
// 排线没有画出：真实长度、插座与最小弯曲半径未知，不能由本模型推断可装配。
