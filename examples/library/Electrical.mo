package Electrical "Minimal analog electrical components, after Modelica.Electrical.Analog"

  type Voltage = Real(unit = "V");
  type Current = Real(unit = "A");
  type Resistance = Real(unit = "Ohm");
  type Capacitance = Real(unit = "F");
  type Inductance = Real(unit = "H");

  connector Pin "Electrical pin: voltage is shared, current sums to zero"
    Voltage v "Potential at the pin";
    flow Current i "Current flowing into the pin";
  end Pin;

  partial model OnePort "A component with two pins carrying the same current"
    Pin p "Positive pin" annotation(Placement(transformation(extent = {{-94.0, -4.0}, {-86.0, 4.0}})));
    Pin n "Negative pin" annotation(Placement(transformation(extent = {{86.0, -4.0}, {94.0, 4.0}})));
    Voltage v "Voltage drop from p to n";
    Current i "Current flowing from p to n";
  equation
    v = p.v - n.v;
    i = p.i;
    p.i + n.i = 0;
  end OnePort;

  model Resistor "Ohm's law: v = R*i"
    extends OnePort;
    parameter Resistance R = 1 "Resistance";
  equation
    v = R * i;
    annotation(Icon(graphics = {Line(points = {{-90, 0}, {-60, 0}}), Rectangle(extent = {{-60, 20}, {60, -20}}), Line(points = {{60, 0}, {90, 0}}), Text(extent = {{-100.0, 62.0}, {100.0, 40.0}}, textString = "%name")}));
  end Resistor;

  model HeatingResistor "A resistor whose resistance rises with its port temperature, losing v*i as heat"
    extends OnePort;
    parameter Resistance R_ref = 1 "Resistance at the reference temperature";
    parameter Real alpha(unit = "1/K") = 0 "Temperature coefficient of resistance";
    parameter Real T_ref(unit = "K") = 293.15 "Reference temperature";
    Resistance R_actual "Resistance at the port temperature";
    Thermal.HeatPort heat_port "Where the ohmic loss goes";
  equation
    R_actual = R_ref * (1 + alpha * (heat_port.T - T_ref));
    v = R_actual * i;
    heat_port.Q_flow = -v * i;
    annotation(Icon(graphics = {Line(points = {{-90, 0}, {-60, 0}}), Rectangle(extent = {{-60, 20}, {60, -20}}), Line(points = {{60, 0}, {90, 0}}), Line(points = {{0, -20}, {0, -58}}), Text(extent = {{-100.0, 62.0}, {100.0, 40.0}}, textString = "%name")}));
  end HeatingResistor;

  model Capacitor "i = C*der(v) -- introduces one state, v"
    extends OnePort;
    parameter Capacitance C = 1 "Capacitance";
  equation
    i = C * der(v);
    annotation(Icon(graphics = {Line(points = {{-90, 0}, {-12, 0}}), Line(points = {{12, 0}, {90, 0}}), Line(points = {{-12, 34}, {-12, -34}}), Line(points = {{12, 34}, {12, -34}}), Text(extent = {{-100.0, 62.0}, {100.0, 40.0}}, textString = "%name")}));
  end Capacitor;

  model Inductor "v = L*der(i) -- introduces one state, i"
    extends OnePort;
    parameter Inductance L = 1 "Inductance";
  equation
    v = L * der(i);
    annotation(Icon(graphics = {Line(points = {{-90, 0}, {-60, 0}}), Line(points = {{-60, 0}, {-60, 14}, {-45, 22}, {-30, 14}, {-30, 0}}), Line(points = {{-30, 0}, {-30, 14}, {-15, 22}, {0, 14}, {0, 0}}), Line(points = {{0, 0}, {0, 14}, {15, 22}, {30, 14}, {30, 0}}), Line(points = {{30, 0}, {30, 14}, {45, 22}, {60, 14}, {60, 0}}), Line(points = {{60, 0}, {90, 0}}), Text(extent = {{-100.0, 62.0}, {100.0, 40.0}}, textString = "%name")}));
  end Inductor;

  model ConstantVoltage "Ideal source holding a fixed voltage"
    extends OnePort;
    parameter Voltage V = 1 "Source voltage";
  equation
    v = V;
    annotation(Icon(graphics = {Line(points = {{-90, 0}, {90, 0}}), Ellipse(extent = {{-30, 30}, {30, -30}}), Text(extent = {{-24, 22}, {-8, 6}}, textString = "+"), Text(extent = {{-100.0, 62.0}, {100.0, 40.0}}, textString = "%name")}));
  end ConstantVoltage;

  model SineVoltage "A sinusoidal source: v = V*sin(2*pi*f*time)"
    extends OnePort;
    parameter Voltage V = 1 "Amplitude";
    parameter Real f(unit = "Hz") = 50 "Frequency";
  equation
    v = V * sin(6.283185307179586 * f * time);
    annotation(Icon(graphics = {Line(points = {{-90, 0}, {90, 0}}), Ellipse(extent = {{-30, 30}, {30, -30}}), Text(extent = {{-100.0, 62.0}, {100.0, 40.0}}, textString = "%name")}));
  end SineVoltage;

  model SignalVoltage "A voltage source driven by a signal: the actuator a controller moves the circuit through"
    extends OnePort;
    Blocks.InPort v_signal "Commanded voltage";
  equation
    v = v_signal.signal;
  end SignalVoltage;

  model HBridge "An ideal H-bridge switched at frequency f: v_ac is +v_dc or -v_dc, with no loss; on at t = 0 for |d| < 0.5"
    Pin p "DC positive" annotation(Placement(transformation(extent = {{-94, 36}, {-86, 44}})));
    Pin n "DC negative" annotation(Placement(transformation(extent = {{-94, -44}, {-86, -36}})));
    Pin a "AC terminal a" annotation(Placement(transformation(extent = {{86, 36}, {94, 44}})));
    Pin b "AC terminal b" annotation(Placement(transformation(extent = {{86, -44}, {94, -36}})));
    parameter Real f(unit = "Hz") = 1000 "Switching frequency";
    parameter Real d = 0 "Phase lag, as a fraction of half a period";
    Real s "Switch state: 1 or -1";
    Voltage v_dc "DC voltage, from p to n";
    Voltage v_ac "AC voltage, from a to b";
  equation
    s = if cos(6.283185307179586 * f * time - 3.141592653589793 * d) >= 0 then 1 else -1;
    v_dc = p.v - n.v;
    v_ac = a.v - b.v;
    v_ac = s * v_dc;
    p.i = -s * a.i;
    p.i + n.i = 0;
    a.i + b.i = 0;
    annotation(Icon(graphics = {Rectangle(extent = {{-86, 60}, {86, -60}}), Text(extent = {{-60, 20}, {60, -20}}, textString = "H"), Text(extent = {{-100.0, 82.0}, {100.0, 62.0}}, textString = "%name")}));
  end HBridge;

  model Ground "Reference potential; every circuit needs exactly one"
    Pin p annotation(Placement(transformation(extent = {{-4.0, 86.0}, {4.0, 94.0}})));
  equation
    p.v = 0;
    annotation(Icon(graphics = {Line(points = {{0, 90}, {0, 20}}), Line(points = {{-46, 20}, {46, 20}}), Line(points = {{-28, 2}, {28, 2}}), Line(points = {{-11, -16}, {11, -16}}), Text(extent = {{-100, -30}, {100, -52}}, textString = "%name")}));
  end Ground;

  model Probe "A 1 V source charging a capacitor through one swappable element"
    replaceable Resistor element(R = 100) constrainedby OnePort "The component under test";
    ConstantVoltage source(V = 1);
    Capacitor c(C = 0.01, v(start = 0, fixed = true));
    Ground ground;
  equation
    connect(source.p, element.p);
    connect(element.n, c.p);
    connect(c.n, source.n);
    connect(source.n, ground.p);
  end Probe;

end Electrical;
