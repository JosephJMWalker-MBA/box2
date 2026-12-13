// Stand-ins for ObservableObject and @Published (Apple's Combine), for type-checking on Linux only.
public protocol ObservableObject: AnyObject {}

@propertyWrapper public struct Published<Value> {
    public var wrappedValue: Value
    public init(wrappedValue: Value) { self.wrappedValue = wrappedValue }
}
