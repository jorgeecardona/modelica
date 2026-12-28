package Magnetic "Lumped magnetic circuits: magnetomotive force and flux"

  connector MagneticPort "Magnetic port: potential is shared, flux sums to zero"
    Real Vm(unit = "A") "Magnetic potential";
    flow Real Phi(unit = "Wb") "Flux flowing into the port";
  end MagneticPort;

  model Ground "Magnetic reference potential; every magnetic circuit needs exactly one"
    MagneticPort port annotation(Placement(transformation(extent = {{-4, 86}, {4, 94}})));
  equation
    port.Vm = 0;
  end Ground;

  model Winding "An ideal coil of N turns: v = N*der(Phi) and Vm = -N*i"
    Electrical.Pin p annotation(Placement(transformation(extent = {{-94, 36}, {-86, 44}})));
    Electrical.Pin n annotation(Placement(transformation(extent = {{-94, -44}, {-86, -36}})));
    MagneticPort port_p annotation(Placement(transformation(extent = {{86, 36}, {94, 44}})));
    MagneticPort port_n annotation(Placement(transformation(extent = {{86, -44}, {94, -36}})));
    parameter Real N = 1 "Number of turns";
    Real v(unit = "V") "Voltage from p to n";
    Real i(unit = "A") "Current from p to n";
    Real Phi(unit = "Wb") "Flux through the coil";
  equation
    v = p.v - n.v;
    i = p.i;
    p.i + n.i = 0;
    Phi = port_p.Phi;
    port_p.Phi + port_n.Phi = 0;
    v = N * der(Phi);
    port_p.Vm - port_n.Vm = -N * i;
  end Winding;

  model LossyCore "A linear core with eddy current loss: Vm = R*Phi + Ke*der(Phi)"
    MagneticPort port_p annotation(Placement(transformation(extent = {{-94, -4}, {-86, 4}})));
    MagneticPort port_n annotation(Placement(transformation(extent = {{86, -4}, {94, 4}})));
    Thermal.HeatPort heat_port "Where the core loss goes";
    parameter Real R(unit = "A/Wb") = 1 "Reluctance";
    parameter Real Ke(unit = "A.s/Wb") = 0 "Eddy current loss coefficient";
    Real Phi(unit = "Wb", start = 0, fixed = true) "Flux through the core";
  equation
    Phi = port_p.Phi;
    port_p.Phi + port_n.Phi = 0;
    port_p.Vm - port_n.Vm = R * Phi + Ke * der(Phi);
    heat_port.Q_flow = -Ke * der(Phi) ^ 2;
  end LossyCore;

end Magnetic;
